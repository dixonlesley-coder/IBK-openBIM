"""Fire-pump rating-curve check — NFPA 20 / SNI 03-6570-2001 acceptance points,
jockey-pump recommendation, duty/standby designation, and pressure-class checks (§P5 fire).

Ported verbatim from packages/mechx_engine/lib/sizing/fire_pump_rating.dart.
"""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

from ..hydraulics import (
    DEFAULT_WATER_DENSITY,
    STANDARD_GRAVITY,
    hydraulic_power,
    shaft_power,
)
from ..units import FlowRate, Head, Power
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases

if TYPE_CHECKING:
    from .pump import PumpDuty

# ── Acceptance-curve constants (// VERIFY — NFPA 20 limits) ───────────────────

k_churn_head_ratio: float = 1.40
kChurnHeadRatio: float = k_churn_head_ratio

k_overload_head_ratio: float = 0.65
kOverloadHeadRatio: float = k_overload_head_ratio

k_overload_flow_ratio: float = 1.50
kOverloadFlowRatio: float = k_overload_flow_ratio

k_overload_efficiency_factor: float = 0.85
kOverloadEfficiencyFactor: float = k_overload_efficiency_factor

k_jockey_flow_fraction: float = 0.01
kJockeyFlowFraction: float = k_jockey_flow_fraction

_FALLBACK_STANDARD_MOTOR_KW: tuple[float, ...] = (
    0.37,
    0.55,
    0.75,
    1.1,
    1.5,
    2.2,
    3.0,
    4.0,
    5.5,
    7.5,
    11.0,
    15.0,
    18.5,
    22.0,
    30.0,
    37.0,
    45.0,
    55.0,
    75.0,
    90.0,
    110.0,
    132.0,
    160.0,
    200.0,
    250.0,
    315.0,
)


def _select_motor(shaft: Power) -> Power:
    try:
        from .pump import select_motor
        return select_motor(shaft)
    except ImportError:
        required = shaft.in_kilo_watts
        for kw in _FALLBACK_STANDARD_MOTOR_KW:
            if kw >= required:
                return Power.kilo_watts(kw)
        return Power.kilo_watts(_FALLBACK_STANDARD_MOTOR_KW[-1])


# ── Curve-point result ────────────────────────────────────────────────────────


@dual_dataclass
class PumpCurvePoint:
    """One point on the fire-pump rating curve (churn / rated / overload)."""

    label: str
    flow: FlowRate
    head: Head
    hydraulic_power: Power
    shaft_power: Power


# ── Designation ───────────────────────────────────────────────────────────────


class PumpDesignation(DartStrEnum):
    """Whether a pump is the lead (duty) or the back-up (standby) unit."""

    duty = "duty"
    standby = "standby"


# ── Full rating result ────────────────────────────────────────────────────────


@dual_dataclass
class FirePumpRatingResult:
    """Output of check_fire_pump_rating: three curve points, motor, jockey, designation."""

    rated_flow: FlowRate
    rated_head: Head
    churn: PumpCurvePoint
    rated: PumpCurvePoint
    overload: PumpCurvePoint
    selected_motor: Power
    oversized: bool
    jockey_flow: FlowRate
    jockey_head: Head
    designation: PumpDesignation
    standby_recommended: bool

    @property
    def verdict(self) -> str:
        return (
            "Motor above standard frame range - specify a custom motor or duty pairs"
            if self.oversized
            else "Motor within standard frame range"
        )


# ── Public API ───────────────────────────────────────────────────────────────


@dual_kwargs
def check_fire_pump_rating(
    rated_flow: FlowRate,
    rated_head: Head,
    pump_efficiency: float = 0.70,
    overload_efficiency_factor: float = k_overload_efficiency_factor,
    jockey_flow_fraction: float = k_jockey_flow_fraction,
    designation: PumpDesignation = PumpDesignation.duty,
    standby_recommended: bool = True,
) -> FirePumpRatingResult:
    """Build the NFPA 20 rating-curve check for a fire pump rated rated_flow @ rated_head."""
    assert 0.0 < pump_efficiency <= 1.0, "pumpEfficiency must be in (0, 1]"
    assert jockey_flow_fraction > 0.0, "jockeyFlowFraction must be positive"
    assert (
        0.0 < overload_efficiency_factor <= 1.0
    ), "overloadEfficiencyFactor must be in (0, 1]"

    desig = (
        designation
        if isinstance(designation, PumpDesignation)
        else PumpDesignation(designation)
    )

    def point(
        label: str,
        q: FlowRate,
        h: Head,
        efficiency: float = 1.0,
    ) -> PumpCurvePoint:
        hyd = hydraulic_power(flow=q, head=h)
        shaft = shaft_power(
            flow=q,
            head=h,
            efficiency=pump_efficiency * efficiency,
        )
        return PumpCurvePoint(
            label=label,
            flow=q,
            head=h,
            hydraulic_power=hyd,
            shaft_power=shaft,
        )

    churn = point(
        "churn",
        FlowRate(0.0),
        Head(rated_head.meters * k_churn_head_ratio),
    )
    rated = point("rated", rated_flow, rated_head)
    overload = point(
        "overload",
        FlowRate(rated_flow.cubic_meters_per_second * k_overload_flow_ratio),
        Head(rated_head.meters * k_overload_head_ratio),
        efficiency=overload_efficiency_factor,
    )

    governing_shaft_w = max(
        churn.shaft_power.watts,
        rated.shaft_power.watts,
        overload.shaft_power.watts,
    )
    governing_shaft = Power(governing_shaft_w)
    selected_motor = _select_motor(governing_shaft)

    oversized = selected_motor.in_kilo_watts < governing_shaft.in_kilo_watts - 1e-9

    jockey_flow = FlowRate(
        rated_flow.cubic_meters_per_second * jockey_flow_fraction
    )
    jockey_head = Head(churn.head.meters + 5.0)  # +5 m maintenance margin

    return FirePumpRatingResult(
        rated_flow=rated_flow,
        rated_head=rated_head,
        churn=churn,
        rated=rated,
        overload=overload,
        selected_motor=selected_motor,
        oversized=oversized,
        jockey_flow=jockey_flow,
        jockey_head=jockey_head,
        designation=desig,
        standby_recommended=standby_recommended,
    )


@dual_kwargs
def fire_pump_duty(
    rated_flow: FlowRate,
    rated_head: Head,
    rating: FirePumpRatingResult,
) -> PumpDuty:
    """Round 12 — the ONE scheduled + electrically fed fire-pump duty."""
    from .pump import PumpDuty, size_pump

    base = size_pump(flow=rated_flow, head=rated_head)
    motor_eff = (
        base.motor_input_power.watts / base.shaft_power.watts
        if base.shaft_power.watts > 0.0
        else 1.0
    )
    governing_shaft = (
        rating.overload.shaft_power.watts
        if rating.overload.shaft_power.watts > base.shaft_power.watts
        else base.shaft_power.watts
    )
    return PumpDuty(
        flow=base.flow,
        head=base.head,
        hydraulic_power=base.hydraulic_power,
        shaft_power=base.shaft_power,
        motor_input_power=Power(governing_shaft * motor_eff),
        selected_motor=rating.selected_motor,
        motor_oversized=rating.oversized,
    )


# ── Pressure class & over-pressure checks (Round 48 / 52 / 63 / Backlog A-3) ──

k_fire_component_max_pressure_kpa: float = 1210.0
kFireComponentMaxPressureKpa: float = k_fire_component_max_pressure_kpa

k_standpipe_max_system_pressure_kpa: float = 2413.0
kStandpipeMaxSystemPressureKpa: float = k_standpipe_max_system_pressure_kpa

k_fire_pressure_class_pn16_kpa: float = 1600.0
kFirePressureClassPn16Kpa: float = k_fire_pressure_class_pn16_kpa


class FirePressureClass(DartStrEnum):
    """Backlog A-3 — pressure class the fire pipework and fittings downstream of a pump carry."""

    standard = "standard"
    pn16 = "pn16"
    pn25 = "pn25"
    zoneRequired = "zoneRequired"

    # Pythonic snake_case enum alias
    zone_required = "zoneRequired"


# Alias for callers referencing FirePipePressureClass.
FirePipePressureClass = FirePressureClass


def fire_pressure_class_for(churn_kpa: float) -> FirePressureClass:
    """The FirePressureClass of a system whose pump churns at churn_kpa."""
    if churn_kpa <= k_fire_component_max_pressure_kpa + 1e-9:
        return FirePressureClass.standard
    if churn_kpa <= k_fire_pressure_class_pn16_kpa + 1e-9:
        return FirePressureClass.pn16
    if churn_kpa <= k_standpipe_max_system_pressure_kpa + 1e-9:
        return FirePressureClass.pn25
    return FirePressureClass.zoneRequired


def fire_pressure_class_label(c: FirePressureClass) -> str:
    """The printed label of FirePressureClass c (a BOM / report / inspector cell)."""
    cls = c if isinstance(c, FirePressureClass) else FirePressureClass(c)
    if cls == FirePressureClass.standard:
        return "Standard 175 psi"
    if cls == FirePressureClass.pn16:
        return "PN16"
    if cls == FirePressureClass.pn25:
        return "PN25 (350 psi)"
    if cls == FirePressureClass.zoneRequired:
        return "Above 350 psi - zone"
    raise ValueError(f"Unsupported FirePressureClass: {c!r}")


@dual_dataclass
class FireOverPressureCheck:
    """Named record returned by fire_over_pressure_check."""

    churn_kpa: float
    rated_kpa: float
    over: bool
    friction_share: float | None = None

    def __iter__(self) -> Iterator[Any]:
        yield self.churn_kpa
        yield self.rated_kpa
        yield self.over
        yield self.friction_share


@dual_kwargs
def fire_over_pressure_check(
    rating: FirePumpRatingResult,
    index_friction_m: float | None = None,
    max_component_kpa: float = k_fire_component_max_pressure_kpa,
) -> FireOverPressureCheck:
    """Round 48 — JUDGE-ONLY over-pressure check of one fire system."""
    rho_g = DEFAULT_WATER_DENSITY * STANDARD_GRAVITY
    churn_kpa = rho_g * rating.churn.head.meters / 1000.0
    rated_kpa = rho_g * rating.rated_head.meters / 1000.0
    rated = rating.rated_head.meters
    return FireOverPressureCheck(
        churn_kpa=churn_kpa,
        rated_kpa=rated_kpa,
        over=churn_kpa > max_component_kpa + 1e-9,
        friction_share=(
            None
            if index_friction_m is None or rated <= 0.0
            else index_friction_m / rated
        ),
    )


@dual_dataclass
class FireStageLift:
    """Round 52 — one series stage for fire_staged_over_pressure_check."""

    rating: FirePumpRatingResult
    suction_lift_m: float
    upstream: int | None = None


@dual_dataclass
class FireStagedOverPressureCheck:
    """Named record returned by fire_staged_over_pressure_check."""

    churn_kpa: float
    rated_kpa: float
    over: bool
    friction_share: float | None
    stage: int

    def __iter__(self) -> Iterator[Any]:
        yield self.churn_kpa
        yield self.rated_kpa
        yield self.over
        yield self.friction_share
        yield self.stage


@dual_kwargs
def fire_staged_over_pressure_check(
    stages: Sequence[FireStageLift],
    system_rated_head_m: float,
    index_friction_m: float | None = None,
    max_component_kpa: float = k_fire_component_max_pressure_kpa,
) -> FireStagedOverPressureCheck:
    """Round 52 — JUDGE-ONLY over-pressure check of a series-pumped fire system."""
    rho_g = DEFAULT_WATER_DENSITY * STANDARD_GRAVITY
    best_churn = 0.0
    best_rated = 0.0
    best_stage = 0
    for k in range(len(stages)):
        churn = 0.0
        rated = 0.0
        seen: set[int] = set()
        j: int | None = k
        while j is not None and 0 <= j < len(stages) and j not in seen:
            seen.add(j)
            churn += stages[j].rating.churn.head.meters
            rated += stages[j].rating.rated_head.meters
            j = stages[j].upstream
        churn -= stages[k].suction_lift_m
        rated -= stages[k].suction_lift_m
        if k == 0 or churn > best_churn:
            best_churn = churn
            best_rated = rated
            best_stage = k
    churn_kpa = rho_g * best_churn / 1000.0
    return FireStagedOverPressureCheck(
        churn_kpa=churn_kpa,
        rated_kpa=rho_g * best_rated / 1000.0,
        over=churn_kpa > max_component_kpa + 1e-9,
        friction_share=(
            None
            if index_friction_m is None or system_rated_head_m <= 0.0
            else index_friction_m / system_rated_head_m
        ),
        stage=best_stage,
    )


from .standpipe_outlet_pressure import fire_pump_downstream_edge_ids

export_camel_aliases(globals())

