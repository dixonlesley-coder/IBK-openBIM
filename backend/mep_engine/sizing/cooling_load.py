"""Room air-conditioning cooling-load estimate — BTU/h, kW and PK.

Ported verbatim from packages/mechx_engine/lib/sizing/cooling_load.dart.
First-pass sensible cooling-load estimate by the area-density rule common in
Indonesian practice, mapped to PK and the nearest standard AC capacity.
"""
from __future__ import annotations

import math

from ..units import Area, Length
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

# 1 watt of cooling = 3.412141633 BTU/h.
k_btu_per_hr_per_watt: float = 3.412141633

# Indonesian market convention: 1 PK ~= 9000 BTU/h of cooling. // VERIFY.
k_btu_per_hr_per_pk: float = 9000.0

# Representative COP for a modern (inverter) AC. // VERIFY.
k_ac_default_cop: float = 3.0


@dual_kwargs
def watts_to_btu_per_hr(watts: float) -> float:
    return watts * k_btu_per_hr_per_watt


@dual_kwargs
def btu_per_hr_to_watts(btu_per_hr: float) -> float:
    return btu_per_hr / k_btu_per_hr_per_watt


@dual_kwargs
def btu_per_hr_to_pk(btu_per_hr: float) -> float:
    return btu_per_hr / k_btu_per_hr_per_pk


@dual_kwargs
def pk_to_btu_per_hr(pk: float) -> float:
    return pk * k_btu_per_hr_per_pk


watts_to_btu_per_hour = watts_to_btu_per_hr
btu_per_hour_to_watts = btu_per_hr_to_watts
btu_per_hour_to_pk = btu_per_hr_to_pk
pk_to_btu_per_hour = pk_to_btu_per_hr


@dual_kwargs
def ac_input_power_w(
    cooling_btu_per_hr: float,
    cop: float = k_ac_default_cop,
) -> float:
    """Electrical input power (W) for an AC delivering cooling_btu_per_hr at cop."""
    assert cop > 0.0, "cop must be positive"
    return btu_per_hr_to_watts(cooling_btu_per_hr) / cop


@dual_kwargs
def cooling_load_btu_per_hr(
    floor_area: Area,
    ceiling_height: Length,
    density_btu_per_hr_per_m2: float,
    reference_ceiling: Length = Length(3.0),
) -> float:
    """Estimated sensible cooling load (BTU/h) for a room by the area-density rule."""
    assert floor_area.square_meters > 0.0, "floorArea must be positive"
    assert ceiling_height.meters > 0.0, "ceilingHeight must be positive"
    assert density_btu_per_hr_per_m2 > 0.0, "density must be positive"
    height_factor = ceiling_height.meters / reference_ceiling.meters
    return floor_area.square_meters * density_btu_per_hr_per_m2 * height_factor


# Standard market AC nominal capacities: (PK, rated BTU/h), ascending. // VERIFY.
standard_ac_capacities: tuple[tuple[float, float], ...] = (
    (0.5, 5000.0),
    (0.75, 7000.0),
    (1.0, 9000.0),
    (1.5, 12000.0),
    (2.0, 18000.0),
    (2.5, 24000.0),
    (3.0, 27000.0),
)


@dual_dataclass
class AcSelection:
    """A recommended single AC unit for a cooling load."""

    pk: float
    nominal_btu_per_hr: float
    exceeds_range: bool

    @property
    def nominal_btu_per_hour(self) -> float:
        return self.nominal_btu_per_hr


@dual_kwargs
def select_ac(required_btu_per_hr: float) -> AcSelection:
    """Smallest standard AC whose nominal capacity >= required_btu_per_hr."""
    for pk, btu in standard_ac_capacities:
        if btu >= required_btu_per_hr:
            return AcSelection(pk=pk, nominal_btu_per_hr=btu, exceeds_range=False)
    last_pk, last_btu = standard_ac_capacities[-1]
    return AcSelection(pk=last_pk, nominal_btu_per_hr=last_btu, exceeds_range=True)


@dual_kwargs
def ladder_pk(btu_per_hr: float) -> float:
    """Market-ladder PK for a cooling load — PK of the smallest standard AC >= btu_per_hr."""
    return select_ac(btu_per_hr).pk


@dual_dataclass
class RoomCoolingCheck:
    """Backlog A-4 — judge-only check of installed AC indoor units against room cooling load."""

    load_btu_per_hr: float
    installed_btu_per_hr: float
    unit_count: int
    per_unit: AcSelection
    units_needed: int
    undersized: bool


@dual_kwargs
def room_cooling_check(
    load_btu_per_hr: float,
    unit_count: int,
) -> RoomCoolingCheck | None:
    """Backlog A-4 — judge-only check of installed AC indoor units in a room."""
    if unit_count <= 0 or load_btu_per_hr <= 0.0:
        return None
    per_unit = select_ac(load_btu_per_hr / unit_count)
    installed = unit_count * per_unit.nominal_btu_per_hr
    largest = standard_ac_capacities[-1][1]
    return RoomCoolingCheck(
        load_btu_per_hr=load_btu_per_hr,
        installed_btu_per_hr=installed,
        unit_count=unit_count,
        per_unit=per_unit,
        units_needed=math.ceil(load_btu_per_hr / largest - 1e-9),
        undersized=per_unit.exceeds_range or (installed + 1e-9 < load_btu_per_hr),
    )


@dual_dataclass
class CoolingLoad:
    """Full cooling-load result for a room: the requirement plus the recommended AC."""

    btu_per_hr: float
    watts: float
    pk: float
    recommended: AcSelection

    @property
    def btu_per_hour(self) -> float:
        return self.btu_per_hr


@dual_kwargs
def estimate_cooling_load(
    floor_area: Area,
    ceiling_height: Length,
    density_btu_per_hr_per_m2: float,
    reference_ceiling: Length = Length(3.0),
) -> CoolingLoad:
    """Estimate the cooling load + recommend an AC for a room."""
    btu = cooling_load_btu_per_hr(
        floor_area=floor_area,
        ceiling_height=ceiling_height,
        density_btu_per_hr_per_m2=density_btu_per_hr_per_m2,
        reference_ceiling=reference_ceiling,
    )
    return CoolingLoad(
        btu_per_hr=btu,
        watts=btu_per_hr_to_watts(btu),
        pk=btu_per_hr_to_pk(btu),
        recommended=select_ac(btu),
    )


export_camel_aliases(globals())
