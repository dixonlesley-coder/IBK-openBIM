"""Pluggable standards interfaces and provenance types.

Defines the shared provenance types (Revision, VerificationStatus, StandardValue)
and the abstract standards interfaces:
  - StandardsProfile (plumbing / mechanical — implemented by SniProfile)
  - ElectricalStandardsProfile (electrical — implemented by PuilProfile)
  - VentilationStandardsProfile (HVAC / ventilation — implemented by SniVentilationProfile)
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Generic, TypeVar

if TYPE_CHECKING:
    from ..units import Current, FlowRate, Pressure, Resistance, Roughness, Velocity, Voltage
    from .puil import BreakerClass, BreakerCurve, CableInstallMethod, ConductorInsulation, ConductorMaterial, CopperBarSize, RefMethod
    from .sni import FlushSystem, Occupancy, PipeMaterial, PlumbingFixture
    from .ventilation import GrilleApplication, RoomType

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Revision:
    """A single revision-history entry for an issuable calculation report."""
    date: str
    description: str
    rev: str = ""


class _DartStrEnum(str, Enum):
    """(str, Enum) base with Dart-parity 0-based .index property."""

    @property
    def index(self) -> int:  # type: ignore[override]
        return list(type(self)).index(self)


class VerificationStatus(_DartStrEnum):
    """Provenance tier for a standard value — the precise honesty surface."""
    sniVerbatim = "sniVerbatim"
    secondarySource = "secondarySource"
    notAnSniClause = "notAnSniClause"


@dataclass(frozen=True, init=False, slots=True)
class StandardValue(Generic[T]):
    """A provenance-tagged value from a published standard."""
    value: T
    unit: str
    citation: str
    verified: bool
    status: VerificationStatus
    source_url: str | None
    note: str | None

    def __init__(
        self,
        value: T,
        *,
        unit: str,
        citation: str,
        verified: bool = False,
        status: VerificationStatus | None = None,
        source_url: str | None = None,
        sourceUrl: str | None = None,
        note: str | None = None,
    ) -> None:
        resolved_status = (
            VerificationStatus(status)
            if status is not None
            else (
                VerificationStatus.sniVerbatim
                if verified
                else VerificationStatus.secondarySource
            )
        )
        resolved_url = sourceUrl if sourceUrl is not None else source_url
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "unit", unit)
        object.__setattr__(self, "citation", citation)
        object.__setattr__(self, "verified", bool(verified))
        object.__setattr__(self, "status", resolved_status)
        object.__setattr__(self, "source_url", resolved_url)
        object.__setattr__(self, "note", note)

    @property
    def sourceUrl(self) -> str | None:
        return self.source_url

    @property
    def is_unverified(self) -> bool:
        return not self.verified

    @property
    def isUnverified(self) -> bool:
        return not self.verified

    def __str__(self) -> str:
        tag = "" if self.verified else " [UNVERIFIED]"
        detail = self.note if self.note is not None else f"{self.value} {self.unit}"
        return f"{self.citation}{tag} — {detail}"


class StandardsProfile(ABC):
    """Pluggable mechanical / plumbing standards interface."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def revision(self) -> str: ...

    @property
    @abstractmethod
    def max_fixture_static_pressure(self) -> StandardValue[Pressure]: ...

    @property
    def maxFixtureStaticPressure(self) -> StandardValue[Pressure]:
        return self.max_fixture_static_pressure

    @property
    @abstractmethod
    def mandatory_pressure_relief_threshold(self) -> StandardValue[Pressure]: ...

    @property
    def mandatoryPressureReliefThreshold(self) -> StandardValue[Pressure]:
        return self.mandatory_pressure_relief_threshold

    @property
    @abstractmethod
    def min_residual_pressure_flush_valve(self) -> StandardValue[Pressure]: ...

    @property
    def minResidualPressureFlushValve(self) -> StandardValue[Pressure]:
        return self.min_residual_pressure_flush_valve

    @property
    @abstractmethod
    def min_residual_pressure_faucet(self) -> StandardValue[Pressure]: ...

    @property
    def minResidualPressureFaucet(self) -> StandardValue[Pressure]:
        return self.min_residual_pressure_faucet

    @property
    @abstractmethod
    def max_supply_velocity(self) -> StandardValue[Velocity]: ...

    @property
    def maxSupplyVelocity(self) -> StandardValue[Velocity]:
        return self.max_supply_velocity

    @property
    @abstractmethod
    def max_drain_velocity(self) -> StandardValue[Velocity]: ...

    @property
    def maxDrainVelocity(self) -> StandardValue[Velocity]:
        return self.max_drain_velocity

    @property
    @abstractmethod
    def demand_method(self) -> StandardValue[str]: ...

    @property
    def demandMethod(self) -> StandardValue[str]:
        return self.demand_method

    @abstractmethod
    def fixture_unit_load(
        self,
        fixture: PlumbingFixture,
        occupancy: Occupancy = ...,
    ) -> float: ...

    def fixtureUnitLoad(
        self,
        fixture: PlumbingFixture,
        occupancy: Any = None,
    ) -> float:
        if occupancy is None:
            return self.fixture_unit_load(fixture)
        return self.fixture_unit_load(fixture, occupancy=occupancy)

    @abstractmethod
    def probable_flow_for_fixture_units(
        self,
        fixture_units: float,
        system: FlushSystem = ...,
    ) -> FlowRate: ...

    def probableFlowForFixtureUnits(
        self,
        fixture_units: float,
        system: Any = None,
    ) -> FlowRate:
        if system is None:
            return self.probable_flow_for_fixture_units(fixture_units)
        return self.probable_flow_for_fixture_units(fixture_units, system=system)

    @abstractmethod
    def hazen_williams_c(self, material: PipeMaterial) -> float: ...

    def hazenWilliamsC(self, material: PipeMaterial) -> float:
        return self.hazen_williams_c(material)

    @abstractmethod
    def absolute_roughness(self, material: PipeMaterial) -> Roughness: ...

    def absoluteRoughness(self, material: PipeMaterial) -> Roughness:
        return self.absolute_roughness(material)

    @property
    @abstractmethod
    def verify_checklist(self) -> list[StandardValue[Any]]: ...

    @property
    def verifyChecklist(self) -> list[StandardValue[Any]]:
        return self.verify_checklist


class ElectricalStandardsProfile(ABC):
    """Pluggable electrical standards interface."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def revision(self) -> str: ...

    @property
    @abstractmethod
    def nominal_line_voltage(self) -> StandardValue[Voltage]: ...

    @property
    def nominalLineVoltage(self) -> StandardValue[Voltage]:
        return self.nominal_line_voltage

    @property
    @abstractmethod
    def nominal_single_phase_voltage(self) -> StandardValue[Voltage]: ...

    @property
    def nominalSinglePhaseVoltage(self) -> StandardValue[Voltage]:
        return self.nominal_single_phase_voltage

    @property
    @abstractmethod
    def nominal_phase_voltage(self) -> StandardValue[Voltage]: ...

    @property
    def nominalPhaseVoltage(self) -> StandardValue[Voltage]:
        return self.nominal_phase_voltage

    @property
    @abstractmethod
    def nominal_frequency_hz(self) -> StandardValue[float]: ...

    @property
    def nominalFrequencyHz(self) -> StandardValue[float]:
        return self.nominal_frequency_hz

    @property
    @abstractmethod
    def max_voltage_drop_general(self) -> StandardValue[float]: ...

    @property
    def maxVoltageDropGeneral(self) -> StandardValue[float]:
        return self.max_voltage_drop_general

    @property
    @abstractmethod
    def max_voltage_drop_lighting(self) -> StandardValue[float]: ...

    @property
    def maxVoltageDropLighting(self) -> StandardValue[float]:
        return self.max_voltage_drop_lighting

    @property
    @abstractmethod
    def continuous_load_factor(self) -> StandardValue[float]: ...

    @property
    def continuousLoadFactor(self) -> StandardValue[float]:
        return self.continuous_load_factor

    @property
    @abstractmethod
    def standard_sections_mm2(self) -> list[float]: ...

    @property
    def standardSectionsMm2(self) -> list[float]:
        return self.standard_sections_mm2

    @property
    @abstractmethod
    def aluminium_min_section_mm2(self) -> float: ...

    @property
    def aluminiumMinSectionMm2(self) -> float:
        return self.aluminium_min_section_mm2

    @abstractmethod
    def min_section_mm2(
        self,
        *,
        lighting: bool,
        trunk: bool,
        three_phase: bool = False,
        threePhase: bool | None = None,
    ) -> float: ...

    def minSectionMm2(
        self,
        *,
        lighting: bool,
        trunk: bool,
        three_phase: bool = False,
        threePhase: bool | None = None,
    ) -> float:
        tp = threePhase if threePhase is not None else three_phase
        return self.min_section_mm2(lighting=lighting, trunk=trunk, three_phase=tp)

    @abstractmethod
    def ref_method_for(self, method: CableInstallMethod) -> RefMethod: ...

    def refMethodFor(self, method: CableInstallMethod) -> RefMethod:
        return self.ref_method_for(method)

    @abstractmethod
    def ampacity(
        self,
        section_mm2: float,
        *,
        insulation: ConductorInsulation = ...,
        material: ConductorMaterial = ...,
        method: CableInstallMethod = ...,
    ) -> Current: ...

    @abstractmethod
    def conductor_resistance_ohm_per_km(
        self,
        section_mm2: float,
        *,
        material: ConductorMaterial = ...,
    ) -> float: ...

    def conductorResistanceOhmPerKm(
        self,
        section_mm2: float,
        *,
        material: Any = None,
    ) -> float:
        if material is None:
            return self.conductor_resistance_ohm_per_km(section_mm2)
        return self.conductor_resistance_ohm_per_km(section_mm2, material=material)

    @property
    @abstractmethod
    def conductor_reactance_ohm_per_km(self) -> float: ...

    @property
    def conductorReactanceOhmPerKm(self) -> float:
        return self.conductor_reactance_ohm_per_km

    @abstractmethod
    def ambient_temp_factors(self, insulation: ConductorInsulation) -> dict[float, float]: ...

    def ambientTempFactors(self, insulation: ConductorInsulation) -> dict[float, float]:
        return self.ambient_temp_factors(insulation)

    @property
    @abstractmethod
    def grouping_factors(self) -> dict[float, float]: ...

    @property
    def groupingFactors(self) -> dict[float, float]:
        return self.grouping_factors

    @property
    @abstractmethod
    def soil_thermal_resistivity_factors(self) -> dict[float, float]: ...

    @property
    def soilThermalResistivityFactors(self) -> dict[float, float]:
        return self.soil_thermal_resistivity_factors

    @property
    @abstractmethod
    def soil_thermal_resistivity_reference_km_w(self) -> float: ...

    @property
    def soilThermalResistivityReferenceKmW(self) -> float:
        return self.soil_thermal_resistivity_reference_km_w

    @abstractmethod
    def ground_temp_factors(self, insulation: ConductorInsulation) -> dict[float, float]: ...

    def groundTempFactors(self, insulation: ConductorInsulation) -> dict[float, float]:
        return self.ground_temp_factors(insulation)

    @property
    @abstractmethod
    def depth_of_laying_factors(self) -> dict[float, float]: ...

    @property
    def depthOfLayingFactors(self) -> dict[float, float]:
        return self.depth_of_laying_factors

    @property
    @abstractmethod
    def mcb_ratings_a(self) -> list[float]: ...

    @property
    def mcbRatingsA(self) -> list[float]:
        return self.mcb_ratings_a

    @property
    @abstractmethod
    def mccb_ratings_a(self) -> list[float]: ...

    @property
    def mccbRatingsA(self) -> list[float]:
        return self.mccb_ratings_a

    @property
    @abstractmethod
    def acb_ratings_a(self) -> list[float]: ...

    @property
    def acbRatingsA(self) -> list[float]:
        return self.acb_ratings_a

    @property
    @abstractmethod
    def standard_breaker_ratings_a(self) -> list[float]: ...

    @property
    def standardBreakerRatingsA(self) -> list[float]:
        return self.standard_breaker_ratings_a

    @abstractmethod
    def breaker_class_for(self, rating_a: float) -> BreakerClass: ...

    def breakerClassFor(self, rating_a: float) -> BreakerClass:
        return self.breaker_class_for(rating_a)

    @abstractmethod
    def recommended_curve(self, *, lighting: bool, motor: bool) -> BreakerCurve: ...

    def recommendedCurve(self, *, lighting: bool, motor: bool) -> BreakerCurve:
        return self.recommended_curve(lighting=lighting, motor=motor)

    @abstractmethod
    def pe_conductor_size_mm2(self, phase_csa_mm2: float) -> float: ...

    def peConductorSizeMm2(self, phase_csa_mm2: float) -> float:
        return self.pe_conductor_size_mm2(phase_csa_mm2)

    @abstractmethod
    def neutral_conductor_size_mm2(self, phase_csa_mm2: float, *, reduced: bool = False) -> float: ...

    def neutralConductorSizeMm2(self, phase_csa_mm2: float, *, reduced: bool = False) -> float:
        return self.neutral_conductor_size_mm2(phase_csa_mm2, reduced=reduced)

    @abstractmethod
    def main_earthing_conductor_mm2(self, supply_pe_mm2: float) -> float: ...

    def mainEarthingConductorMm2(self, supply_pe_mm2: float) -> float:
        return self.main_earthing_conductor_mm2(supply_pe_mm2)

    @abstractmethod
    def main_bonding_conductor_mm2(self, supply_pe_mm2: float) -> float: ...

    def mainBondingConductorMm2(self, supply_pe_mm2: float) -> float:
        return self.main_bonding_conductor_mm2(supply_pe_mm2)

    @property
    @abstractmethod
    def max_earth_resistance(self) -> StandardValue[Resistance]: ...

    @property
    def maxEarthResistance(self) -> StandardValue[Resistance]:
        return self.max_earth_resistance

    @property
    @abstractmethod
    def copper_busbar_table(self) -> list[CopperBarSize]: ...

    @property
    def copperBusbarTable(self) -> list[CopperBarSize]:
        return self.copper_busbar_table

    @property
    @abstractmethod
    def copper_current_density_a_per_mm2(self) -> float: ...

    @property
    def copperCurrentDensityAPerMm2(self) -> float:
        return self.copper_current_density_a_per_mm2

    @property
    @abstractmethod
    def max_ways_per_busbar(self) -> int: ...

    @property
    def maxWaysPerBusbar(self) -> int:
        return self.max_ways_per_busbar

    @property
    @abstractmethod
    def max_busbar_section_current_a(self) -> Current: ...

    @property
    def maxBusbarSectionCurrentA(self) -> Current:
        return self.max_busbar_section_current_a

    @property
    @abstractmethod
    def busbar_short_time_density_a_per_mm2(self) -> float: ...

    @property
    def busbarShortTimeDensityAPerMm2(self) -> float:
        return self.busbar_short_time_density_a_per_mm2

    @abstractmethod
    def busbar_peak_factor(self, fault_ka: float) -> float: ...

    def busbarPeakFactor(self, fault_ka: float) -> float:
        return self.busbar_peak_factor(fault_ka)

    @property
    @abstractmethod
    def verify_checklist(self) -> list[StandardValue[Any]]: ...

    @property
    def verifyChecklist(self) -> list[StandardValue[Any]]:
        return self.verify_checklist


class VentilationStandardsProfile(ABC):
    """Pluggable air-ventilation standards interface."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def revision(self) -> str: ...

    @abstractmethod
    def recommended_ach(self, type: RoomType) -> StandardValue[float]: ...  # noqa: A002

    def recommendedAch(self, type: RoomType) -> StandardValue[float]:  # noqa: A002
        return self.recommended_ach(type)

    @abstractmethod
    def cooling_load_density_btu_per_hr_m2(self, type: RoomType) -> StandardValue[float]: ...  # noqa: A002

    def coolingLoadDensityBtuPerHrM2(self, type: RoomType) -> StandardValue[float]:  # noqa: A002
        return self.cooling_load_density_btu_per_hr_m2(type)

    @abstractmethod
    def grille_application_for(self, type: RoomType) -> GrilleApplication: ...  # noqa: A002

    def grilleApplicationFor(self, type: RoomType) -> GrilleApplication:  # noqa: A002
        return self.grille_application_for(type)

    @property
    @abstractmethod
    def verify_checklist(self) -> list[StandardValue[Any]]: ...

    @property
    def verifyChecklist(self) -> list[StandardValue[Any]]:
        return self.verify_checklist
