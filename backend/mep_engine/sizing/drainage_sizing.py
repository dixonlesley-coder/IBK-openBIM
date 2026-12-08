"""Gravity-drainage pipe sizing — the §7 "gravity" code path.

Ported verbatim from packages/mechx_engine/lib/sizing/drainage_sizing.dart.
Implements DFU capacity tables (branch, stack, vent, WC count & trap floors,
vent developed-length table) and Manning-based partial-full circular-pipe
hydraulics.
"""
from __future__ import annotations

import math

from ..hydraulics import manning_flow_full, manning_velocity
from ..standards.sni import PlumbingFixture
from ..units import Diameter, FlowRate, Length, Velocity
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

# ── Drainage / vent fixture units + code capacity tables ───────────────────

# Minimum self-cleansing mean velocity for a gravity drain (m/s). // VERIFY.
k_self_cleansing_velocity_mps: float = 0.6


@dual_kwargs
def drainage_fixture_unit(fixture: PlumbingFixture | str) -> float:
    """Drainage Fixture Unit load contributed by fixture to the sanitary system."""
    resolved = PlumbingFixture(fixture)
    if resolved == PlumbingFixture.waterClosetFlushValve:
        return 8.0
    if resolved == PlumbingFixture.waterClosetFlushTank:
        return 4.0
    if resolved == PlumbingFixture.urinalFlushTank:
        return 4.0
    if resolved == PlumbingFixture.urinalFlushValve:
        return 4.0
    if resolved == PlumbingFixture.lavatory:
        return 1.0
    if resolved == PlumbingFixture.shower:
        return 2.0
    if resolved == PlumbingFixture.bathtub:
        return 2.0
    if resolved == PlumbingFixture.kitchenSink:
        return 2.0
    return 0.0


# Round 30 / Round 17 — IPC Table 710.1(2) horizontal fixture branch capacities.
_BRANCH_DFU_TABLE: tuple[tuple[float, float], ...] = (
    (3.0, 40.0),
    (6.0, 50.0),
    (12.0, 65.0),
    (20.0, 75.0),
    (160.0, 100.0),
    (360.0, 125.0),
    (620.0, 150.0),
    (1400.0, 200.0),
    (2500.0, 250.0),
    (3900.0, 300.0),
)

# Round 30 r2 / Round 17 — IPC Table 710.1(2) stack capacities.
_STACK_DFU_TABLE: tuple[tuple[float, float], ...] = (
    (2.0, 40.0),
    (10.0, 50.0),
    (20.0, 65.0),
    (42.0, 75.0),
    (240.0, 100.0),
    (540.0, 125.0),
    (960.0, 150.0),
    (2200.0, 200.0),
    (3800.0, 250.0),
    (6000.0, 300.0),
)

# Round 9 — UPC Table 703.2 vent maximum units.
_VENT_DFU_TABLE: tuple[tuple[float, float], ...] = (
    (1.0, 32.0),
    (8.0, 40.0),
    (24.0, 50.0),
    (48.0, 65.0),
    (84.0, 75.0),
    (256.0, 100.0),
    (600.0, 125.0),
    (1380.0, 150.0),
)

# Nominal vent pipe series (mm) the half-drain floor rounds UP into.
_VENT_SERIES_MM: tuple[float, ...] = (32.0, 40.0, 50.0, 65.0, 75.0, 100.0, 125.0, 150.0)

# Smallest vent diameter permitted anywhere (1 1/4 in).
k_min_vent_mm: float = 32.0


def _lookup(table: tuple[tuple[float, float], ...], dfu: float) -> float:
    for max_dfu, mm in table:
        if dfu <= max_dfu:
            return mm
    return table[-1][1]


@dual_kwargs
def drain_diameter_for_dfu(dfu: float, is_stack: bool) -> Diameter:
    """Minimum sanitary diameter for dfu drainage fixture units."""
    return Diameter.mm(_lookup(_STACK_DFU_TABLE if is_stack else _BRANCH_DFU_TABLE, dfu))


@dual_kwargs
def vent_diameter_for_dfu(
    dfu: float,
    served_drain_mm: float | None = None,
) -> Diameter:
    """Minimum vent diameter for dfu drainage fixture units (floored at 1/2 served drain)."""
    mm = _lookup(_VENT_DFU_TABLE, dfu)
    if served_drain_mm is not None and served_drain_mm > 0.0:
        half = served_drain_mm / 2.0
        floor = _VENT_SERIES_MM[-1]
        for v in _VENT_SERIES_MM:
            if v >= half - 1e-9:
                floor = v
                break
        if floor > mm:
            mm = floor
    if mm < k_min_vent_mm:
        mm = k_min_vent_mm
    return Diameter.mm(mm)


@dual_kwargs
def drain_dfu_exceeds_table(dfu: float, is_stack: bool) -> bool:
    """True when dfu exceeds the top row of the stack / branch DFU table."""
    return dfu > (_STACK_DFU_TABLE if is_stack else _BRANCH_DFU_TABLE)[-1][0]


@dual_kwargs
def vent_dfu_exceeds_table(dfu: float) -> bool:
    """Vent analogue of drain_dfu_exceeds_table."""
    return dfu > _VENT_DFU_TABLE[-1][0]


# Round 58 — UPC Table 703.2 maximum developed length column for vent piping (mm, m).
k_vent_max_developed_length_m: tuple[tuple[float, float], ...] = (
    (32.0, 45.0 * 0.3048),
    (40.0, 60.0 * 0.3048),
    (50.0, 120.0 * 0.3048),
    (65.0, 180.0 * 0.3048),
    (75.0, 212.0 * 0.3048),
    (100.0, 300.0 * 0.3048),
    (125.0, 390.0 * 0.3048),
    (150.0, 510.0 * 0.3048),
)


@dual_kwargs
def vent_diameter_for_length(mm: float, developed_length_m: float) -> float:
    """Round 58 — smallest vent diameter (mm) >= mm covering developed_length_m."""
    for d, max_l in k_vent_max_developed_length_m:
        if d + 1e-9 >= mm and developed_length_m <= max_l + 1e-9:
            return d
    top_d = k_vent_max_developed_length_m[-1][0]
    return mm if mm > top_d else top_d


@dual_kwargs
def vent_length_exceeds_table(developed_length_m: float) -> bool:
    """Round 58 — true when developed_length_m exceeds the DN150 row of UPC 703.2."""
    return developed_length_m > k_vent_max_developed_length_m[-1][1] + 1e-9


# Minimum drain diameter (mm) for any drainage branch or stack carrying a WC.
k_min_wc_drain_mm: float = 75.0

# Round 9 — maximum WCs permitted on a DN75 horizontal branch / stack.
k_max_wc_on_dn75_branch: int = 2
k_max_wc_on_dn75_stack: int = 6

# Drain floor once WC count exceeds the DN75 limits above (4 in / DN100).
k_wc_row_drain_mm: float = 100.0


@dual_kwargs
def min_drain_mm_for_wc_count(wc_count: int, is_stack: bool) -> float:
    """Minimum drain diameter (mm) for an edge carrying wc_count water closets."""
    if wc_count <= 0:
        return 0.0
    limit = k_max_wc_on_dn75_stack if is_stack else k_max_wc_on_dn75_branch
    return k_wc_row_drain_mm if wc_count > limit else k_min_wc_drain_mm


# Round 9 — minimum trap/outlet floor for floor drain, shower, or urinal (2 in / DN50).
k_min_trap_drain_mm: float = 50.0


@dual_kwargs
def is_dn50_trap_fixture(fixture: PlumbingFixture | str) -> bool:
    """True for fixtures whose trap imposes the k_min_trap_drain_mm floor."""
    resolved = PlumbingFixture(fixture)
    return (
        resolved == PlumbingFixture.shower
        or resolved == PlumbingFixture.urinalFlushTank
        or resolved == PlumbingFixture.urinalFlushValve
    )


@dual_kwargs
def is_water_closet(fixture: PlumbingFixture | str) -> bool:
    """True for fixtures that impose the k_min_wc_drain_mm floor."""
    resolved = PlumbingFixture(fixture)
    return (
        resolved == PlumbingFixture.waterClosetFlushTank
        or resolved == PlumbingFixture.waterClosetFlushValve
    )


# ── Partial-full hydraulics ────────────────────────────────────────────────


@dual_kwargs
def partial_full_capacity_factor(fill_ratio: float) -> float:
    """Exact Manning partial-full circular-pipe capacity ratio Q(r) / Q_full."""
    assert 0.0 < fill_ratio <= 1.0, "fillRatio must be in (0, 1]"
    if fill_ratio >= 1.0:
        return 1.0
    theta = 2.0 * math.acos(1.0 - 2.0 * fill_ratio)
    area_ratio = (theta - math.sin(theta)) / (2.0 * math.pi)
    radius_ratio = (theta - math.sin(theta)) / theta
    return float(area_ratio * math.pow(radius_ratio, 2.0 / 3.0))


# ── Standard diameters ─────────────────────────────────────────────────────

standard_drain_diameters_mm: tuple[float, ...] = (
    50.0,
    75.0,
    100.0,
    125.0,
    150.0,
    200.0,
    250.0,
    300.0,
)


# ── Result type ────────────────────────────────────────────────────────────


@dual_dataclass
class DrainageSizingResult:
    """Output of size_for_flow: the chosen pipe and its performance at full bore."""

    diameter: Diameter
    full_bore_capacity: FlowRate
    usable_capacity: FlowRate
    full_bore_velocity: Velocity
    self_cleansing: bool


# ── Sizing function ────────────────────────────────────────────────────────


@dual_kwargs
def size_for_flow(
    flow: FlowRate,
    slope: float,
    fill_ratio: float = 0.5,
    manning_n: float = 0.010,
) -> DrainageSizingResult:
    """Select the smallest standard drain diameter carrying flow at slope <= fill_ratio."""
    assert 0.0 < fill_ratio <= 1.0, "fillRatio must be in (0, 1]"
    assert slope > 0.0, "slope must be positive"
    assert manning_n > 0.0, "manningN must be positive"
    assert flow.cubic_meters_per_second >= 0.0, "flow must be non-negative"

    fill_factor = partial_full_capacity_factor(fill_ratio)
    required_full_bore = flow.cubic_meters_per_second / fill_factor

    chosen: Diameter | None = None
    for dmm in standard_drain_diameters_mm:
        d = Diameter.mm(dmm)
        q_full = manning_flow_full(d, manning_n=manning_n, slope=slope)
        if q_full.cubic_meters_per_second >= required_full_bore:
            chosen = d
            break

    selected = (
        chosen if chosen is not None else Diameter.mm(standard_drain_diameters_mm[-1])
    )

    q_full = manning_flow_full(selected, manning_n=manning_n, slope=slope)
    v_full = manning_velocity(
        manning_n=manning_n,
        hydraulic_radius=Length(selected.meters / 4.0),
        slope=slope,
    )
    self_cleansing = v_full.meters_per_second >= k_self_cleansing_velocity_mps

    return DrainageSizingResult(
        diameter=selected,
        full_bore_capacity=q_full,
        usable_capacity=FlowRate(q_full.cubic_meters_per_second * fill_factor),
        full_bore_velocity=v_full,
        self_cleansing=self_cleansing,
    )


export_camel_aliases(globals())
