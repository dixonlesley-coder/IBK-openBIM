"""Detailed (heat-gain) cooling-load estimate — transparent component breakdown.

Ported verbatim from packages/mechx_engine/lib/sizing/cooling_load_detailed.dart.
Sums steady-state sensible (transmission, solar, internal, ventilation) and
latent (people, ventilation) heat-gain streams and surfaces all // VERIFY
coefficients via detailed_cooling_verify_checklist.
"""
from __future__ import annotations

import functools
import math
from typing import Any

from ..standards.sni import StandardValue, VerificationStatus
from ..units import Area, FlowRate, Length
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .cooling_load import AcSelection, btu_per_hr_to_pk, select_ac, watts_to_btu_per_hr


def _dart_round(x: float) -> int:
    if x >= 0.0:
        i = math.floor(x)
        return i + 1 if (x - i) >= 0.5 else i
    i = math.ceil(x)
    return i - 1 if (i - x) >= 0.5 else i


# ── Representative // VERIFY coefficients ──────────────────────────────────

k_default_design_delta_t_k: float = 9.0
k_default_design_delta_tk: float = k_default_design_delta_t_k
kDefaultDesignDeltaTK: float = k_default_design_delta_t_k

k_default_design_delta_w_kg_per_kg: float = 0.010

k_default_wall_u_value: float = 2.5
k_default_roof_u_value: float = 1.5
k_default_glass_u_value: float = 3.0

k_default_glass_shgc: float = 0.65
k_default_solar_irradiance_w_per_m2: float = 300.0

k_default_person_sensible_w: float = 75.0
k_default_person_latent_w: float = 55.0
k_default_people_density_per_m2: float = 0.1

k_default_lighting_w_per_m2: float = 10.0
k_default_equipment_w_per_m2: float = 12.0

k_default_ventilation_ach: float = 1.0

k_air_density_kg_per_m3: float = 1.2
k_air_cp_j_per_kg_k: float = 1005.0
k_air_cp_j_per_kgk: float = k_air_cp_j_per_kg_k
kAirCpJPerKgK: float = k_air_cp_j_per_kg_k
k_water_latent_heat_j_per_kg: float = 2450000.0


# ── Inputs ─────────────────────────────────────────────────────────────────


@dual_dataclass
class EnvelopeSurface:
    """One exposed envelope surface (wall/roof/glass): its area and U-value."""

    area: Area
    u_value_w_per_m2_k: float

    @property
    def u_value_w_per_m2k(self) -> float:
        return self.u_value_w_per_m2_k


_orig_envelope_init = EnvelopeSurface.__init__


@functools.wraps(_orig_envelope_init)
def _envelope_init(self: EnvelopeSurface, *args: Any, **kwargs: Any) -> None:
    if "u_value_w_per_m2k" in kwargs and "u_value_w_per_m2_k" not in kwargs:
        kwargs["u_value_w_per_m2_k"] = kwargs.pop("u_value_w_per_m2k")
    _orig_envelope_init(self, *args, **kwargs)


EnvelopeSurface.__init__ = _envelope_init  # type: ignore[method-assign]


@dual_dataclass
class DetailedCoolingLoadInputs:
    """Inputs for estimate_detailed_cooling_load."""

    floor_area: Area
    ceiling_height: Length
    wall_area: Area = Area(0.0)
    roof_area: Area = Area(0.0)
    glass_area: Area = Area(0.0)
    wall_u_value: float = k_default_wall_u_value
    roof_u_value: float = k_default_roof_u_value
    glass_u_value: float = k_default_glass_u_value
    glass_shgc: float = k_default_glass_shgc
    solar_irradiance_w_per_m2: float = k_default_solar_irradiance_w_per_m2
    delta_t_k: float = k_default_design_delta_t_k
    delta_w_kg_per_kg: float = k_default_design_delta_w_kg_per_kg
    occupant_count: int | None = None
    people_density_per_m2: float = k_default_people_density_per_m2
    person_sensible_w: float = k_default_person_sensible_w
    person_latent_w: float = k_default_person_latent_w
    lighting_w_per_m2: float = k_default_lighting_w_per_m2
    equipment_w_per_m2: float = k_default_equipment_w_per_m2
    ventilation_airflow: FlowRate | None = None
    ventilation_ach: float = k_default_ventilation_ach

    @property
    def delta_tk(self) -> float:
        return self.delta_t_k

    @property
    def resolved_occupants(self) -> int:
        """Number of occupants for display (explicit count, else density x area rounded)."""
        if self.occupant_count is not None:
            return self.occupant_count
        return _dart_round(self.people_density_per_m2 * self.floor_area.square_meters)

    @property
    def resolved_occupants_exact(self) -> float:
        """Occupant count used for people gains (explicit count, else fractional density x area)."""
        if self.occupant_count is not None:
            return float(self.occupant_count)
        return self.people_density_per_m2 * self.floor_area.square_meters

    @property
    def resolved_ventilation_airflow(self) -> FlowRate:
        """Ventilation airflow (m^3/s) — explicit value, else ACH x volume / 3600."""
        if self.ventilation_airflow is not None:
            return self.ventilation_airflow
        return FlowRate(
            self.floor_area.square_meters
            * self.ceiling_height.meters
            * self.ventilation_ach
            / 3600.0
        )


_orig_inputs_init = DetailedCoolingLoadInputs.__init__


@functools.wraps(_orig_inputs_init)
def _inputs_init(self: DetailedCoolingLoadInputs, *args: Any, **kwargs: Any) -> None:
    if "delta_tk" in kwargs and "delta_t_k" not in kwargs:
        kwargs["delta_t_k"] = kwargs.pop("delta_tk")
    _orig_inputs_init(self, *args, **kwargs)


DetailedCoolingLoadInputs.__init__ = _inputs_init  # type: ignore[method-assign]


# ── Component primitives ───────────────────────────────────────────────────


@dual_kwargs
def transmission_gain_w(
    s: EnvelopeSurface,
    delta_t_k: float | None = None,
    *,
    delta_tk: float | None = None,
) -> float:
    """Conduction/transmission gain Q = U * A * dT through one surface (W)."""
    dt = delta_t_k if delta_t_k is not None else delta_tk
    if dt is None:
        raise TypeError("transmission_gain_w() missing required argument 'delta_t_k'")
    return s.u_value_w_per_m2_k * s.area.square_meters * dt


@dual_kwargs
def solar_gain_w(
    glass_area: Area,
    shgc: float,
    irradiance_w_per_m2: float,
) -> float:
    """Solar gain through glazing Q = SHGC * irradiance * area (W)."""
    return shgc * irradiance_w_per_m2 * glass_area.square_meters


@dual_kwargs
def ventilation_sensible_w(
    airflow: FlowRate,
    delta_t_k: float | None = None,
    *,
    delta_tk: float | None = None,
) -> float:
    """Sensible ventilation/infiltration gain Q = rho * cp * V_dot * dT (W)."""
    dt = delta_t_k if delta_t_k is not None else delta_tk
    if dt is None:
        raise TypeError("ventilation_sensible_w() missing required argument 'delta_t_k'")
    return k_air_density_kg_per_m3 * k_air_cp_j_per_kg_k * airflow.cubic_meters_per_second * dt


@dual_kwargs
def ventilation_latent_w(
    airflow: FlowRate,
    delta_w_kg_per_kg: float,
) -> float:
    """Latent ventilation/infiltration gain Q = rho * h_fg * V_dot * dw (W)."""
    return (
        k_air_density_kg_per_m3
        * k_water_latent_heat_j_per_kg
        * airflow.cubic_meters_per_second
        * delta_w_kg_per_kg
    )


# ── Result ─────────────────────────────────────────────────────────────────


@dual_dataclass
class DetailedCoolingLoad:
    """Transparent component breakdown of the detailed cooling load."""

    transmission_w: float
    solar_w: float
    people_sensible_w: float
    people_latent_w: float
    lighting_w: float
    equipment_w: float
    ventilation_sensible_w: float
    ventilation_latent_w: float
    occupants: int
    ventilation_airflow: FlowRate

    @property
    def sensible_w(self) -> float:
        return (
            self.transmission_w
            + self.solar_w
            + self.people_sensible_w
            + self.lighting_w
            + self.equipment_w
            + self.ventilation_sensible_w
        )

    @property
    def latent_w(self) -> float:
        return self.people_latent_w + self.ventilation_latent_w

    @property
    def total_w(self) -> float:
        return self.sensible_w + self.latent_w

    @property
    def sensible_heat_ratio(self) -> float:
        return self.sensible_w / self.total_w if self.total_w > 0.0 else 1.0

    @property
    def total_btu_per_hr(self) -> float:
        return watts_to_btu_per_hr(self.total_w)

    @property
    def total_btu_per_hour(self) -> float:
        return self.total_btu_per_hr

    @property
    def total_pk(self) -> float:
        return btu_per_hr_to_pk(self.total_btu_per_hr)

    @property
    def recommended(self) -> AcSelection:
        return select_ac(self.total_btu_per_hr)


# ── Estimator ──────────────────────────────────────────────────────────────


@dual_kwargs
def estimate_detailed_cooling_load(
    inputs: DetailedCoolingLoadInputs,
) -> DetailedCoolingLoad:
    """Compute the detailed (heat-gain) cooling load for a room from inputs."""
    assert inputs.floor_area.square_meters > 0.0, "floorArea must be positive"
    assert inputs.ceiling_height.meters > 0.0, "ceilingHeight must be positive"

    transmission = (
        transmission_gain_w(
            EnvelopeSurface(area=inputs.wall_area, u_value_w_per_m2_k=inputs.wall_u_value),
            inputs.delta_t_k,
        )
        + transmission_gain_w(
            EnvelopeSurface(area=inputs.roof_area, u_value_w_per_m2_k=inputs.roof_u_value),
            inputs.delta_t_k,
        )
        + transmission_gain_w(
            EnvelopeSurface(area=inputs.glass_area, u_value_w_per_m2_k=inputs.glass_u_value),
            inputs.delta_t_k,
        )
    )

    solar = solar_gain_w(
        glass_area=inputs.glass_area,
        shgc=inputs.glass_shgc,
        irradiance_w_per_m2=inputs.solar_irradiance_w_per_m2,
    )

    occupants = inputs.resolved_occupants
    occupants_exact = inputs.resolved_occupants_exact
    people_sensible = occupants_exact * inputs.person_sensible_w
    people_latent = occupants_exact * inputs.person_latent_w
    lighting = inputs.lighting_w_per_m2 * inputs.floor_area.square_meters
    equipment = inputs.equipment_w_per_m2 * inputs.floor_area.square_meters

    vent_air = inputs.resolved_ventilation_airflow
    vent_sensible = ventilation_sensible_w(airflow=vent_air, delta_t_k=inputs.delta_t_k)
    vent_latent = ventilation_latent_w(
        airflow=vent_air,
        delta_w_kg_per_kg=inputs.delta_w_kg_per_kg,
    )

    return DetailedCoolingLoad(
        transmission_w=transmission,
        solar_w=solar,
        people_sensible_w=people_sensible,
        people_latent_w=people_latent,
        lighting_w=lighting,
        equipment_w=equipment,
        ventilation_sensible_w=vent_sensible,
        ventilation_latent_w=vent_latent,
        occupants=occupants,
        ventilation_airflow=vent_air,
    )


detailed_cooling_verify_checklist: list[StandardValue[Any]] = [
    StandardValue(
        "envelope U-values (wall/roof/glass)",
        unit="W/m2.K",
        citation="general HVAC practice (ASHRAE Fundamentals) — not an SNI clause",
        verified=False,
        status=VerificationStatus.secondarySource,
        note=(
            "Representative steady-state U-values (wall ~2.5, roof ~1.5, glass "
            "~3.0 W/m2.K); confirm against the actual construction / an SNI "
            "envelope audit."
        ),
    ),
    StandardValue(
        "glazing solar gain (SHGC + design irradiance)",
        unit="SHGC / W/m2",
        citation="general HVAC practice — not an SNI clause",
        verified=False,
        status=VerificationStatus.secondarySource,
        note=(
            "SHGC ~0.65 (clear glass) and ~300 W/m2 peak-hour irradiance are "
            "representative; confirm against the glazing spec + a solar study."
        ),
    ),
    StandardValue(
        "internal gains (people sensible/latent, lighting, equipment)",
        unit="W / W/m2",
        citation="general HVAC practice (ASHRAE) — not an SNI clause",
        verified=False,
        status=VerificationStatus.secondarySource,
        note=(
            "Person ~75 W sensible / ~55 W latent (seated light work), "
            "lighting ~10 W/m2, equipment ~12 W/m2, ~0.1 people/m2; confirm "
            "against the occupancy + lighting + equipment schedule."
        ),
    ),
    StandardValue(
        "outdoor design conditions (dT, dw) + infiltration rate",
        unit="K / kg/kg / ACH",
        citation="general HVAC practice — not an SNI clause",
        verified=False,
        status=VerificationStatus.secondarySource,
        note=(
            "Design dT ~9 K, dw ~0.010 kg/kg, ~1 ACH outdoor air, air rho "
            "1.2 kg/m3, cp 1005 J/kg.K, h_fg 2.45 MJ/kg are representative "
            "hot-humid figures; confirm against the site design conditions."
        ),
    ),
]


export_camel_aliases(globals())
