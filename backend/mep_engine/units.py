"""Typed SI quantities — the single internal unit system for the MEP engine.

Ported from packages/mechx_engine/lib/units.dart.
Every quantity stores its value in SI base units (m, m², m/s, m³/s, Pa, W, A, V, VA, var, Ω, J).
Provides both Pythonic snake_case and Dart-parity camelCase accessors/constructors so all ported
modules interoperate cleanly.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import total_ordering

_CUBIC_METRES_PER_CUBIC_FOOT = 0.028316846592


@total_ordering
@dataclass(frozen=True, slots=True)
class Length:
    """Length in metres (m)."""
    meters: float

    @staticmethod
    def mm(millimeters: float) -> Length:
        return Length(float(millimeters) / 1000.0)

    @staticmethod
    def cm(centimeters: float) -> Length:
        return Length(float(centimeters) / 100.0)

    @staticmethod
    def km(kilometers: float) -> Length:
        return Length(float(kilometers) * 1000.0)

    @property
    def in_millimeters(self) -> float:
        return self.meters * 1000.0

    @property
    def inMillimeters(self) -> float:
        return self.meters * 1000.0

    @property
    def in_centimeters(self) -> float:
        return self.meters * 100.0

    @property
    def inCentimeters(self) -> float:
        return self.meters * 100.0

    def __float__(self) -> float:
        return float(self.meters)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Length):
            return self.meters < other.meters
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Diameter:
    """Pipe / duct inside diameter in metres (m)."""
    meters: float

    @staticmethod
    def mm(millimeters: float) -> Diameter:
        return Diameter(float(millimeters) / 1000.0)

    @property
    def in_millimeters(self) -> float:
        return self.meters * 1000.0

    @property
    def inMillimeters(self) -> float:
        return self.meters * 1000.0

    def __float__(self) -> float:
        return float(self.meters)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Diameter):
            return self.meters < other.meters
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Area:
    """Cross-sectional / surface area in square metres (m²)."""
    square_meters: float

    @property
    def squareMeters(self) -> float:
        return self.square_meters

    @staticmethod
    def square_millimeters(mm2: float) -> Area:
        return Area(float(mm2) / 1e6)

    @staticmethod
    def squareMillimeters(mm2: float) -> Area:
        return Area(float(mm2) / 1e6)

    @property
    def in_square_millimeters(self) -> float:
        return self.square_meters * 1e6

    @property
    def inSquareMillimeters(self) -> float:
        return self.square_meters * 1e6

    def __float__(self) -> float:
        return float(self.square_meters)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Area):
            return self.square_meters < other.square_meters
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Velocity:
    """Flow velocity in metres per second (m/s)."""
    meters_per_second: float

    @property
    def metersPerSecond(self) -> float:
        return self.meters_per_second

    def __float__(self) -> float:
        return float(self.meters_per_second)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Velocity):
            return self.meters_per_second < other.meters_per_second
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class FlowRate:
    """Volumetric flow rate in cubic metres per second (m³/s)."""
    cubic_meters_per_second: float

    @property
    def cubicMetersPerSecond(self) -> float:
        return self.cubic_meters_per_second

    @staticmethod
    def liters_per_second(lps: float) -> FlowRate:
        return FlowRate(float(lps) / 1000.0)

    @staticmethod
    def litersPerSecond(lps: float) -> FlowRate:
        return FlowRate(float(lps) / 1000.0)

    @staticmethod
    def liters_per_minute(lpm: float) -> FlowRate:
        return FlowRate(float(lpm) / 60000.0)

    @staticmethod
    def litersPerMinute(lpm: float) -> FlowRate:
        return FlowRate(float(lpm) / 60000.0)

    @staticmethod
    def cubic_meters_per_hour(m3h: float) -> FlowRate:
        return FlowRate(float(m3h) / 3600.0)

    @staticmethod
    def cubicMetersPerHour(m3h: float) -> FlowRate:
        return FlowRate(float(m3h) / 3600.0)

    @staticmethod
    def cubic_feet_per_minute(cfm: float) -> FlowRate:
        return FlowRate(float(cfm) * _CUBIC_METRES_PER_CUBIC_FOOT / 60.0)

    @staticmethod
    def cubicFeetPerMinute(cfm: float) -> FlowRate:
        return FlowRate(float(cfm) * _CUBIC_METRES_PER_CUBIC_FOOT / 60.0)

    @property
    def in_liters_per_second(self) -> float:
        return self.cubic_meters_per_second * 1000.0

    @property
    def inLitersPerSecond(self) -> float:
        return self.cubic_meters_per_second * 1000.0

    @property
    def in_liters_per_minute(self) -> float:
        return self.cubic_meters_per_second * 60000.0

    @property
    def inLitersPerMinute(self) -> float:
        return self.cubic_meters_per_second * 60000.0

    @property
    def in_cubic_meters_per_hour(self) -> float:
        return self.cubic_meters_per_second * 3600.0

    @property
    def inCubicMetersPerHour(self) -> float:
        return self.cubic_meters_per_second * 3600.0

    @property
    def in_cubic_feet_per_minute(self) -> float:
        return self.cubic_meters_per_second * 60.0 / _CUBIC_METRES_PER_CUBIC_FOOT

    @property
    def inCubicFeetPerMinute(self) -> float:
        return self.cubic_meters_per_second * 60.0 / _CUBIC_METRES_PER_CUBIC_FOOT

    def __float__(self) -> float:
        return float(self.cubic_meters_per_second)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, FlowRate):
            return self.cubic_meters_per_second < other.cubic_meters_per_second
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Pressure:
    """Pressure in pascals (Pa)."""
    pascals: float

    @staticmethod
    def kilo_pascals(kpa: float) -> Pressure:
        return Pressure(float(kpa) * 1000.0)

    @staticmethod
    def kilopascals(kpa: float) -> Pressure:
        return Pressure(float(kpa) * 1000.0)

    @staticmethod
    def kiloPascals(kpa: float) -> Pressure:
        return Pressure(float(kpa) * 1000.0)

    @staticmethod
    def bar(bar_val: float) -> Pressure:
        return Pressure(float(bar_val) * 1e5)

    @property
    def in_kilo_pascals(self) -> float:
        return self.pascals / 1000.0

    @property
    def in_kilopascals(self) -> float:
        return self.pascals / 1000.0

    @property
    def inKiloPascals(self) -> float:
        return self.pascals / 1000.0

    @property
    def in_bar(self) -> float:
        return self.pascals / 1e5

    @property
    def inBar(self) -> float:
        return self.pascals / 1e5

    def __float__(self) -> float:
        return float(self.pascals)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Pressure):
            return self.pascals < other.pascals
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Head:
    """Pressure expressed as head of fluid, in metres (m)."""
    meters: float

    def __float__(self) -> float:
        return float(self.meters)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Head):
            return self.meters < other.meters
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Power:
    """Mechanical / hydraulic / active electrical power in watts (W)."""
    watts: float

    @staticmethod
    def kilo_watts(kw: float) -> Power:
        return Power(float(kw) * 1000.0)

    @staticmethod
    def kilowatts(kw: float) -> Power:
        return Power(float(kw) * 1000.0)

    @staticmethod
    def kiloWatts(kw: float) -> Power:
        return Power(float(kw) * 1000.0)

    @property
    def in_kilo_watts(self) -> float:
        return self.watts / 1000.0

    @property
    def in_kilowatts(self) -> float:
        return self.watts / 1000.0

    @property
    def inKiloWatts(self) -> float:
        return self.watts / 1000.0

    def __float__(self) -> float:
        return float(self.watts)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Power):
            return self.watts < other.watts
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Roughness:
    """Absolute wall roughness ε in metres (m)."""
    meters: float

    @staticmethod
    def mm(millimeters: float) -> Roughness:
        return Roughness(float(millimeters) / 1000.0)

    @property
    def in_millimeters(self) -> float:
        return self.meters * 1000.0

    @property
    def inMillimeters(self) -> float:
        return self.meters * 1000.0

    def __float__(self) -> float:
        return float(self.meters)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Roughness):
            return self.meters < other.meters
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Current:
    """Electric current in amperes (A)."""
    amperes: float

    @staticmethod
    def milliamperes(ma: float) -> Current:
        return Current(float(ma) / 1000.0)

    @staticmethod
    def kiloamperes(ka: float) -> Current:
        return Current(float(ka) * 1000.0)

    @property
    def in_milliamperes(self) -> float:
        return self.amperes * 1000.0

    @property
    def inMilliamperes(self) -> float:
        return self.amperes * 1000.0

    @property
    def in_kiloamperes(self) -> float:
        return self.amperes / 1000.0

    @property
    def inKiloamperes(self) -> float:
        return self.amperes / 1000.0

    def __float__(self) -> float:
        return float(self.amperes)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Current):
            return self.amperes < other.amperes
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Voltage:
    """Electric potential in volts (V)."""
    volts: float

    @staticmethod
    def kilovolts(kv: float) -> Voltage:
        return Voltage(float(kv) * 1000.0)

    @property
    def in_kilovolts(self) -> float:
        return self.volts / 1000.0

    @property
    def inKilovolts(self) -> float:
        return self.volts / 1000.0

    def __float__(self) -> float:
        return float(self.volts)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Voltage):
            return self.volts < other.volts
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class ApparentPower:
    """Apparent power in volt-amperes (VA)."""
    volt_amperes: float

    @property
    def voltAmperes(self) -> float:
        return self.volt_amperes

    @staticmethod
    def kilovolt_amperes(kva: float) -> ApparentPower:
        return ApparentPower(float(kva) * 1000.0)

    @staticmethod
    def kilovoltAmperes(kva: float) -> ApparentPower:
        return ApparentPower(float(kva) * 1000.0)

    @property
    def in_kilovolt_amperes(self) -> float:
        return self.volt_amperes / 1000.0

    @property
    def inKilovoltAmperes(self) -> float:
        return self.volt_amperes / 1000.0

    def __float__(self) -> float:
        return float(self.volt_amperes)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, ApparentPower):
            return self.volt_amperes < other.volt_amperes
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class ReactivePower:
    """Reactive power in volt-amperes reactive (var)."""
    volt_amperes_reactive: float

    @property
    def voltAmperesReactive(self) -> float:
        return self.volt_amperes_reactive

    @staticmethod
    def kilovar(kvar: float) -> ReactivePower:
        return ReactivePower(float(kvar) * 1000.0)

    @property
    def in_kilovar(self) -> float:
        return self.volt_amperes_reactive / 1000.0

    @property
    def inKilovar(self) -> float:
        return self.volt_amperes_reactive / 1000.0

    def __float__(self) -> float:
        return float(self.volt_amperes_reactive)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, ReactivePower):
            return self.volt_amperes_reactive < other.volt_amperes_reactive
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Resistance:
    """Electrical resistance / impedance magnitude in ohms (Ω)."""
    ohms: float

    @staticmethod
    def milliohms(mohm: float) -> Resistance:
        return Resistance(float(mohm) / 1000.0)

    @property
    def in_milliohms(self) -> float:
        return self.ohms * 1000.0

    @property
    def inMilliohms(self) -> float:
        return self.ohms * 1000.0

    def __float__(self) -> float:
        return float(self.ohms)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Resistance):
            return self.ohms < other.ohms
        return NotImplemented


@total_ordering
@dataclass(frozen=True, slots=True)
class Energy:
    """Energy in joules (J)."""
    joules: float

    @staticmethod
    def kilowatt_hours(kwh: float) -> Energy:
        return Energy(float(kwh) * 3.6e6)

    @staticmethod
    def kilowattHours(kwh: float) -> Energy:
        return Energy(float(kwh) * 3.6e6)

    @property
    def in_kilowatt_hours(self) -> float:
        return self.joules / 3.6e6

    @property
    def inKilowattHours(self) -> float:
        return self.joules / 3.6e6

    def __float__(self) -> float:
        return float(self.joules)

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Energy):
            return self.joules < other.joules
        return NotImplemented
