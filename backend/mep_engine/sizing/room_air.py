"""Room air-side sizing engine — AHU / FCU / fan + duct + diffuser sizer driven by ACH.

Ported verbatim from packages/mechx_engine/lib/sizing/room_air.dart.
Composes air_change_flow, select_standard_grille, duct_sizing, and size_fan to
auto-size single-room and multi-zone HVAC air systems.
"""
from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, ROUND_HALF_UP
import math

from ..network.network import ServiceType, default_duct_roughness_for_service
from ..units import Area, Diameter, FlowRate, Length, Pressure, Roughness, Velocity
from ._types import (
    DartStrEnum,
    DuctShape,
    DuctSizingMethod,
    dual_dataclass,
    dual_kwargs,
    export_camel_aliases,
)
from .air_velocity import AirTerminalKind, terminal_face_velocity_max
from . import duct_sizing as duct
from .fan import FanDuty, size_fan
from .grille_sizing import (
    GrilleApplication,
    GrilleSizingResult,
    select_standard_grille,
    standard_grille_face_for_gross_area,
    standard_grille_faces_mm,
)


def _to_fixed(val: float, digits: int) -> str:
    if val == 0.0:
        val = 0.0
    q = Decimal(10) ** -digits
    return str(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


class AirEquipmentKind(DartStrEnum):
    """The unit serving the room — affects the assumed internal static pressure."""

    ahu = "ahu"
    fcu = "fcu"
    fan = "fan"


@dual_kwargs
def air_equipment_label(kind: AirEquipmentKind | str) -> str:
    """Human-readable label for kind."""
    resolved = AirEquipmentKind(kind)
    if resolved == AirEquipmentKind.ahu:
        return "AHU"
    if resolved == AirEquipmentKind.fcu:
        return "FCU"
    return "Fan"


@dual_kwargs
def default_internal_static(kind: AirEquipmentKind | str) -> Pressure:
    """Default internal static pressure (filter + coil + casing) for kind."""
    resolved = AirEquipmentKind(kind)
    if resolved == AirEquipmentKind.ahu:
        return Pressure(250.0)
    if resolved == AirEquipmentKind.fcu:
        return Pressure(50.0)
    return Pressure(0.0)


@dual_kwargs
def room_volume_m3(floor_area: Area, ceiling_height: Length) -> float:
    """Room volume (m^3) = floor area x ceiling height."""
    return floor_area.square_meters * ceiling_height.meters


@dual_kwargs
def air_change_flow(
    floor_area: Area,
    ceiling_height: Length,
    air_changes_per_hour: float,
) -> FlowRate:
    """Design airflow for a room from its volume and target air-change rate."""
    assert floor_area.square_meters > 0.0, "floorArea must be positive"
    assert ceiling_height.meters > 0.0, "ceilingHeight must be positive"
    assert air_changes_per_hour > 0.0, "airChangesPerHour must be positive"
    volume = room_volume_m3(floor_area, ceiling_height)
    return FlowRate(volume * air_changes_per_hour / 3600.0)


@dual_dataclass
class TerminalBank:
    """One auto-counted bank of identical air terminals (supply or return)."""

    count: int
    airflow_each: FlowRate
    each: GrilleSizingResult

    @property
    def face_mm(self) -> tuple[float, float]:
        """Round 27 — selected standard rectangular face of one terminal (width x height mm)."""
        return standard_grille_face_for_gross_area(self.each.gross_face_area)


_LARGEST_STANDARD_GROSS_M2: float = max(
    (f[0] / 1000.0) * (f[1] / 1000.0) for f in standard_grille_faces_mm
)


def _auto_terminals(
    airflow: FlowRate,
    face_velocity: Velocity,
    free_area_ratio: float,
) -> TerminalBank:
    max_per_terminal = (
        _LARGEST_STANDARD_GROSS_M2 * free_area_ratio * face_velocity.meters_per_second
    )
    count = max(1, math.ceil(airflow.cubic_meters_per_second / max_per_terminal))
    each_flow = FlowRate(airflow.cubic_meters_per_second / count)
    return TerminalBank(
        count=count,
        airflow_each=each_flow,
        each=select_standard_grille(
            airflow=each_flow,
            max_face_velocity=face_velocity,
            free_area_ratio=free_area_ratio,
        ),
    )


@dual_dataclass
class RoomAirResult:
    """Full air-side sizing outcome for one room."""

    room_volume_m3: float
    air_changes_per_hour: float
    airflow: FlowRate
    equipment_kind: AirEquipmentKind
    supply: TerminalBank
    return_: TerminalBank
    supply_duct_round: duct.DuctSizingResult | None
    supply_duct_rect: duct.RectangularDuctResult | None
    equipment: FanDuty
    extract_only: bool = False

    @property
    def extract(self) -> TerminalBank | None:
        """The exhaust-grille bank of an extract_only room (None otherwise)."""
        return self.return_ if self.extract_only else None

    @property
    def airflow_cfm(self) -> float:
        """Total design airflow in CFM."""
        return self.airflow.in_cubic_feet_per_minute

    @property
    def supply_duct_diameter(self) -> Diameter:
        """Equivalent circular diameter of the supply trunk."""
        if self.supply_duct_round is not None:
            return self.supply_duct_round.diameter
        assert self.supply_duct_rect is not None
        return self.supply_duct_rect.equivalent_diameter

    @property
    def supply_duct_velocity(self) -> Velocity:
        """Mean velocity in the supply trunk."""
        if self.supply_duct_round is not None:
            return self.supply_duct_round.actual_velocity
        assert self.supply_duct_rect is not None
        return self.supply_duct_rect.actual_velocity

    @property
    def trunk_over_capacity(self) -> bool:
        """Round 27 — true when the trunk was clamped to the largest standard size."""
        if self.supply_duct_round is not None:
            return self.supply_duct_round.over_capacity
        if self.supply_duct_rect is not None:
            return self.supply_duct_rect.over_capacity
        return False


@dual_kwargs
def size_room_air(
    floor_area: Area,
    ceiling_height: Length,
    air_changes_per_hour: float,
    equipment_kind: AirEquipmentKind | str = AirEquipmentKind.fcu,
    grille_application: GrilleApplication | str = GrilleApplication.office,
    free_area_ratio: float = 0.8,
    duct_shape: DuctShape | str = DuctShape.round,
    duct_method: DuctSizingMethod | str = DuctSizingMethod.velocity,
    max_duct_velocity: Velocity = Velocity(5.0),
    duct_equal_friction_pa: float = 1.0,
    duct_aspect_ratio: float = 1.5,
    assumed_duct_run: Length = Length(15.0),
    fitting_factor: float = 1.3,
    supply_terminal_loss: Pressure = Pressure(30.0),
    return_terminal_loss: Pressure = Pressure(20.0),
    equipment_internal_static: Pressure | None = None,
    fan_efficiency: float = 0.65,
    motor_efficiency: float = 0.90,
    extract_only: bool = False,
    trunk_roughness: Roughness | None = None,
) -> RoomAirResult:
    """Size the complete air system for a room from its geometry and target ACH."""
    eq_kind = AirEquipmentKind(equipment_kind)
    grille_app = GrilleApplication(grille_application)
    shape = DuctShape(duct_shape)
    method = DuctSizingMethod(duct_method)

    volume = room_volume_m3(floor_area, ceiling_height)
    airflow = air_change_flow(
        floor_area=floor_area,
        ceiling_height=ceiling_height,
        air_changes_per_hour=air_changes_per_hour,
    )

    # Backlog F-2 — count and face banks on terminal_face_velocity_max.
    supply_face = terminal_face_velocity_max(AirTerminalKind.supply, grille_app)
    return_face = terminal_face_velocity_max(
        AirTerminalKind.returnOrExhaust, grille_app
    )
    ret_bank = _auto_terminals(airflow, return_face, free_area_ratio)
    supply_bank = (
        TerminalBank(count=0, airflow_each=FlowRate(0.0), each=ret_bank.each)
        if extract_only
        else _auto_terminals(airflow, supply_face, free_area_ratio)
    )

    # Backlog F-1 — trunk roughness matches default_duct_roughness_for_service.
    roughness = (
        trunk_roughness
        if trunk_roughness is not None
        else default_duct_roughness_for_service(
            ServiceType.exhaust if extract_only else ServiceType.duct
        )
    )

    round_res: duct.DuctSizingResult | None = None
    rect_res: duct.RectangularDuctResult | None = None
    if shape == DuctShape.rectangular:
        picked_rect = (
            duct.size_rectangular_by_equal_friction(
                airflow=airflow,
                target_pa_per_metre=duct_equal_friction_pa,
                aspect_ratio=duct_aspect_ratio,
                max_velocity=max_duct_velocity,
            )
            if method == DuctSizingMethod.equalFriction
            else duct.size_rectangular_by_velocity(
                airflow=airflow,
                max_velocity=max_duct_velocity,
                aspect_ratio=duct_aspect_ratio,
            )
        )
        friction_per_metre = duct.duct_friction_pa_per_metre(
            airflow,
            picked_rect.equivalent_diameter,
            roughness=roughness,
        )
        rect_res = duct.RectangularDuctResult(
            width=picked_rect.width,
            height=picked_rect.height,
            equivalent_diameter=picked_rect.equivalent_diameter,
            actual_velocity=picked_rect.actual_velocity,
            friction_per_metre_pa=friction_per_metre,
            over_capacity=picked_rect.over_capacity,
        )
    else:
        picked_round = (
            duct.size_by_equal_friction(
                airflow=airflow,
                target_pa_per_metre=duct_equal_friction_pa,
                max_velocity=max_duct_velocity,
            )
            if method == DuctSizingMethod.equalFriction
            else duct.size_by_velocity(
                airflow=airflow,
                max_velocity=max_duct_velocity,
            )
        )
        friction_per_metre = duct.duct_friction_pa_per_metre(
            airflow,
            picked_round.diameter,
            roughness=roughness,
        )
        round_res = duct.DuctSizingResult(
            diameter=picked_round.diameter,
            actual_velocity=picked_round.actual_velocity,
            friction_per_metre_pa=friction_per_metre,
            over_capacity=picked_round.over_capacity,
        )

    kind = AirEquipmentKind.fan if extract_only else eq_kind
    internal = (
        equipment_internal_static
        if equipment_internal_static is not None
        else default_internal_static(kind)
    )
    duct_loss = friction_per_metre * assumed_duct_run.meters * fitting_factor
    total_static = Pressure(
        internal.pascals
        + duct_loss
        + (0.0 if extract_only else supply_terminal_loss.pascals)
        + return_terminal_loss.pascals
    )
    equipment = size_fan(
        airflow=airflow,
        total_static_pressure=total_static,
        fan_efficiency=fan_efficiency,
        motor_efficiency=motor_efficiency,
    )

    return RoomAirResult(
        room_volume_m3=volume,
        air_changes_per_hour=air_changes_per_hour,
        airflow=airflow,
        equipment_kind=kind,
        supply=supply_bank,
        return_=ret_bank,
        supply_duct_round=round_res,
        supply_duct_rect=rect_res,
        equipment=equipment,
        extract_only=extract_only,
    )


# ── Multi-zone aggregation ─────────────────────────────────────────────────


class ExhaustStrategy(DartStrEnum):
    """How the central unit balances supply against extract."""

    returnAll = "returnAll"
    supplyAll = "supplyAll"
    balanced = "balanced"


@dual_kwargs
def exhaust_strategy_label(strategy: ExhaustStrategy | str) -> str:
    """Human-readable label for strategy."""
    resolved = ExhaustStrategy(strategy)
    if resolved == ExhaustStrategy.returnAll:
        return "Return-all (recirculating)"
    if resolved == ExhaustStrategy.supplyAll:
        return "Supply-all (once-through)"
    return "Balanced supply + extract"


k_default_zone_diversity_factor: float = 0.9


@dual_dataclass
class ZoneContribution:
    """One zone's contribution to the central system."""

    zone: RoomAirResult
    airflow_fraction: float


@dual_dataclass
class MultiZoneResult:
    """Aggregated air-side result for one central unit serving several zones."""

    diversity_factor: float
    summed_airflow: FlowRate
    aggregated_airflow: FlowRate
    summed_return_airflow: FlowRate
    make_up_exhaust_imbalance_m3s: float
    make_up_exhaust_balance_note: str
    equipment: FanDuty
    contributions: list[ZoneContribution]

    @property
    def aggregated_airflow_cfm(self) -> float:
        """Diversified design airflow in CFM."""
        return self.aggregated_airflow.in_cubic_feet_per_minute


def _make_up_exhaust_note(
    *,
    strategy: ExhaustStrategy,
    supply_m3s: float,
    return_m3s: float,
    imbalance_m3s: float,
) -> str:
    supply_lps = _to_fixed(supply_m3s * 1000.0, 0)
    return_lps = _to_fixed(return_m3s * 1000.0, 0)
    label = exhaust_strategy_label(strategy)
    if abs(imbalance_m3s) < 1e-6:
        return f"{label}: supply = extract = {supply_lps} L/s (balanced)."
    mag_lps = _to_fixed(abs(imbalance_m3s) * 1000.0, 0)
    if imbalance_m3s > 0.0:
        return (
            f"{label}: supply {supply_lps} L/s vs extract {return_lps} L/s — net "
            f"{mag_lps} L/s SUPPLY (positive pressure; make-up handled by extract / "
            "infiltration). VERIFY against the ventilation strategy."
        )
    return (
        f"{label}: supply {supply_lps} L/s vs extract {return_lps} L/s — net "
        f"{mag_lps} L/s EXTRACT (negative pressure; make-up air needed). VERIFY "
        "against the ventilation strategy."
    )


@dual_kwargs
def multi_zone_air_system(
    zones: Sequence[RoomAirResult],
    diversity_factor: float = k_default_zone_diversity_factor,
    exhaust_strategy: ExhaustStrategy | str = ExhaustStrategy.returnAll,
    fan_efficiency: float = 0.65,
    motor_efficiency: float = 0.90,
) -> MultiZoneResult:
    """Aggregate several already-sized rooms onto one central AHU/fan."""
    zone_list = list(zones)
    assert len(zone_list) > 0, "zones must not be empty"
    assert 0.0 < diversity_factor <= 1.0, "diversityFactor in (0,1]"
    resolved_strategy = ExhaustStrategy(exhaust_strategy)

    summed = sum(z.airflow.cubic_meters_per_second for z in zone_list)
    aggregated = summed * diversity_factor

    summed_return = (
        0.0 if resolved_strategy == ExhaustStrategy.supplyAll else summed
    )
    aggregated_return = summed_return * diversity_factor

    imbalance = aggregated - aggregated_return
    note = _make_up_exhaust_note(
        strategy=resolved_strategy,
        supply_m3s=aggregated,
        return_m3s=aggregated_return,
        imbalance_m3s=imbalance,
    )

    governing_static = max(
        z.equipment.total_static_pressure.pascals for z in zone_list
    )

    equipment = size_fan(
        airflow=FlowRate(aggregated),
        total_static_pressure=Pressure(governing_static),
        fan_efficiency=fan_efficiency,
        motor_efficiency=motor_efficiency,
    )

    contributions = [
        ZoneContribution(
            zone=z,
            airflow_fraction=(
                z.airflow.cubic_meters_per_second / summed if summed > 0.0 else 0.0
            ),
        )
        for z in zone_list
    ]

    return MultiZoneResult(
        diversity_factor=diversity_factor,
        summed_airflow=FlowRate(summed),
        aggregated_airflow=FlowRate(aggregated),
        summed_return_airflow=FlowRate(summed_return),
        make_up_exhaust_imbalance_m3s=imbalance,
        make_up_exhaust_balance_note=note,
        equipment=equipment,
        contributions=contributions,
    )


export_camel_aliases(globals())
