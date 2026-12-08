"""Backlog G-2 — electric storage water heater sizing (ASHRAE fixture-demand method).

Ported verbatim from packages/mechx_engine/lib/sizing/water_heater.dart.
Sizes recovery, storage tank, and heating element from the hot-water fixtures
served by a placed NodeComponent.waterHeater:
  hourly demand    H  = Σ (fixture count × gal/h per fixture at 60 °C)
  probable max     Pm = H × demand factor            (recovery, L/h)
  storage          S  = Pm × storage-capacity factor (litres)
  heating power    kW = Pm [L/h] × 4.186 × (60 − 25) / 3600 / 0.98
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
import math
from typing import Any

from ..standards.profile import StandardValue
from ..standards.sni import Occupancy, PlumbingFixture, SniProfile
from ..units import Power
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

# Litres per US gallon (exact by definition).
K_LITRES_PER_US_GALLON: float = 3.785411784
k_litres_per_us_gallon: float = K_LITRES_PER_US_GALLON

# Stored / delivered hot-water temperature (°C) the table is calculated at (140 °F). // VERIFY
K_WATER_HEATER_STORED_TEMP_C: float = 60.0
k_water_heater_stored_temp_c: float = K_WATER_HEATER_STORED_TEMP_C

# Cold-water inlet temperature (°C) for the heating power. // VERIFY
K_WATER_HEATER_INLET_TEMP_C: float = 25.0
k_water_heater_inlet_temp_c: float = K_WATER_HEATER_INLET_TEMP_C

# Specific heat used for the element power (kJ/(kg·K)), water at 1 kg/L.
K_WATER_HEATER_SPECIFIC_HEAT_KJ: float = 4.186
k_water_heater_specific_heat_kj: float = K_WATER_HEATER_SPECIFIC_HEAT_KJ

# Heating efficiency of an electric storage heater (element → water). // VERIFY
K_WATER_HEATER_EFFICIENCY: float = 0.98
k_water_heater_efficiency: float = K_WATER_HEATER_EFFICIENCY

# ASHRAE "apartment" column (gal/h per fixture at 60 °C) — PRIVATE occupancy. // VERIFY
K_HOT_WATER_GPH_APARTMENT: dict[PlumbingFixture, float] = {
    PlumbingFixture.lavatory: 2.0,
    PlumbingFixture.bathtub: 20.0,
    PlumbingFixture.kitchenSink: 10.0,
    PlumbingFixture.shower: 30.0,
}
k_hot_water_gph_apartment: dict[PlumbingFixture, float] = K_HOT_WATER_GPH_APARTMENT

# ASHRAE "office" column (gal/h per fixture at 60 °C) — PUBLIC / ASSEMBLY occupancy. // VERIFY
K_HOT_WATER_GPH_OFFICE: dict[PlumbingFixture, float] = {
    PlumbingFixture.lavatory: 6.0,
    PlumbingFixture.kitchenSink: 20.0,
    PlumbingFixture.shower: 30.0,
}
k_hot_water_gph_office: dict[PlumbingFixture, float] = K_HOT_WATER_GPH_OFFICE

# ASHRAE demand factor (probable maximum ÷ hourly demand). // VERIFY
K_HOT_WATER_DEMAND_FACTOR_APARTMENT: float = 0.30
k_hot_water_demand_factor_apartment: float = K_HOT_WATER_DEMAND_FACTOR_APARTMENT

K_HOT_WATER_DEMAND_FACTOR_OFFICE: float = 0.30
k_hot_water_demand_factor_office: float = K_HOT_WATER_DEMAND_FACTOR_OFFICE

# ASHRAE storage-capacity factor (storage ÷ probable maximum). // VERIFY
K_HOT_WATER_STORAGE_FACTOR_APARTMENT: float = 1.25
k_hot_water_storage_factor_apartment: float = K_HOT_WATER_STORAGE_FACTOR_APARTMENT

K_HOT_WATER_STORAGE_FACTOR_OFFICE: float = 2.00
k_hot_water_storage_factor_office: float = K_HOT_WATER_STORAGE_FACTOR_OFFICE

# Standard storage-tank sizes (litres), ascending.
K_WATER_HEATER_TANK_LADDER_L: list[float] = [
    50.0,
    80.0,
    100.0,
    150.0,
    200.0,
    300.0,
    500.0,
    750.0,
    1000.0,
    1500.0,
    2000.0,
]
k_water_heater_tank_ladder_l: list[float] = K_WATER_HEATER_TANK_LADDER_L

# Standard heating-element ratings (kW), ascending.
K_WATER_HEATER_ELEMENT_LADDER_KW: list[float] = [
    1.5,
    2.0,
    3.0,
    4.5,
    6.0,
    9.0,
    12.0,
    18.0,
    24.0,
    36.0,
]
k_water_heater_element_ladder_kw: list[float] = K_WATER_HEATER_ELEMENT_LADDER_KW

# The ONE verify-checklist entry behind every figure above (SniProfile.waterHeaterFixtureDemand).
water_heater_verify_item: StandardValue[Any] = SniProfile().water_heater_fixture_demand


@dual_dataclass
class WaterHeaterDesign:
    """The sized duty of one water heater."""

    fixtures: dict[PlumbingFixture, int]
    unrated_fixtures: int
    column: str
    hourly_demand_lph: float
    demand_factor: float
    storage_factor: float
    recovery_lph: float
    storage_required_l: float
    tank_l: float
    heating_kw_required: float
    element_kw: float
    tank_beyond_ladder: bool
    element_beyond_ladder: bool

    @property
    def element_recovery_lph(self) -> float:
        """The recovery the SELECTED element delivers (L/h at 60 °C)."""
        return (
            self.element_kw
            * k_water_heater_efficiency
            * 3600.0
            / (
                k_water_heater_specific_heat_kj
                * (k_water_heater_stored_temp_c - k_water_heater_inlet_temp_c)
            )
        )

    @property
    def element_power(self) -> Power:
        """The element rating as a Power (the electrical load)."""
        return Power(self.element_kw * 1000.0)


def _ladder_up(v: float, ladder: Sequence[float], beyond_step: float) -> float:
    """Round v UP to the first ladder rung >= it, or beyond_step increments above top rung."""
    for r in ladder:
        if r >= v - 1e-9:
            return float(r)
    return math.ceil(v / beyond_step - 1e-9) * beyond_step


@dual_kwargs
def size_water_heater(
    fixtures: Iterable[PlumbingFixture | str | None],
    occupancy: Occupancy | str,
) -> WaterHeaterDesign | None:
    """Size a water heater serving fixtures at occupancy. None when no rated fixture is served."""
    occ = occupancy if isinstance(occupancy, Occupancy) else Occupancy(occupancy)
    private = occ == Occupancy.private
    gph = k_hot_water_gph_apartment if private else k_hot_water_gph_office
    counts: dict[PlumbingFixture, int] = {}
    unrated = 0
    gal = 0.0
    for raw_f in fixtures:
        if raw_f is None:
            unrated += 1
            continue
        f = raw_f if isinstance(raw_f, PlumbingFixture) else PlumbingFixture(raw_f)
        row = gph.get(f)
        if row is None:
            unrated += 1
            continue
        counts[f] = counts.get(f, 0) + 1
        gal += row

    if gal <= 0.0:
        return None

    demand_factor = (
        k_hot_water_demand_factor_apartment
        if private
        else k_hot_water_demand_factor_office
    )
    storage_factor = (
        k_hot_water_storage_factor_apartment
        if private
        else k_hot_water_storage_factor_office
    )
    hourly = gal * k_litres_per_us_gallon
    recovery = hourly * demand_factor
    storage = recovery * storage_factor
    kw = (
        recovery
        * k_water_heater_specific_heat_kj
        * (k_water_heater_stored_temp_c - k_water_heater_inlet_temp_c)
        / 3600.0
        / k_water_heater_efficiency
    )
    return WaterHeaterDesign(
        fixtures=dict(counts),
        unrated_fixtures=unrated,
        column="apartment" if private else "office",
        hourly_demand_lph=hourly,
        demand_factor=demand_factor,
        storage_factor=storage_factor,
        recovery_lph=recovery,
        storage_required_l=storage,
        tank_l=_ladder_up(storage, k_water_heater_tank_ladder_l, 100.0),
        heating_kw_required=kw,
        element_kw=_ladder_up(kw, k_water_heater_element_ladder_kw, 0.5),
        tank_beyond_ladder=storage > k_water_heater_tank_ladder_l[-1] + 1e-9,
        element_beyond_ladder=kw > k_water_heater_element_ladder_kw[-1] + 1e-9,
    )


@dual_kwargs
def water_heater_phases(
    element_kw: float,
    single_phase_max_w: float = 5500.0,
) -> int:
    """The element's supply phases: single-phase up to single_phase_max_w, three-phase above."""
    return 1 if element_kw * 1000.0 <= single_phase_max_w + 1e-9 else 3


export_camel_aliases(globals())
