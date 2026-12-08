"""Indonesian SNI standards profile — pluggable data + lookups.

Ported verbatim from packages/mechx_engine/lib/standards/sni.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any

from ..units import FlowRate, Pressure, Roughness, Velocity
from .profile import Revision, StandardValue, StandardsProfile, VerificationStatus, _DartStrEnum


class PipeMaterial(_DartStrEnum):
    """Pipe materials the engine knows roughness/HW-C for."""
    pvc = "pvc"
    hdpe = "hdpe"
    copper = "copper"
    galvanizedIron = "galvanizedIron"
    ductileIron = "ductileIron"
    steel = "steel"


class FlushSystem(_DartStrEnum):
    """Flush-system type — SNI Gambar 1 demand curve branches."""
    flushTank = "flushTank"
    flushValve = "flushValve"


class Occupancy(_DartStrEnum):
    """Occupancy class for UBAP fixture-unit loads (SNI 8153:2015 Tabel 3 columns)."""
    private = "private"
    public = "public"
    assembly = "assembly"


class PlumbingFixture(_DartStrEnum):
    """Plumbing fixtures with assigned UBAP (unit beban alat plambing) loads."""
    waterClosetFlushValve = "waterClosetFlushValve"
    waterClosetFlushTank = "waterClosetFlushTank"
    urinalFlushTank = "urinalFlushTank"
    urinalFlushValve = "urinalFlushValve"
    lavatory = "lavatory"
    shower = "shower"
    bathtub = "bathtub"
    kitchenSink = "kitchenSink"
    hoseBibb = "hoseBibb"


# Cross-module alias so callers referencing FixtureType or PlumbingFixture share the exact Enum.
FixtureType = PlumbingFixture


def is_flush_valve_fixture(f: PlumbingFixture | None) -> bool:
    """True when f is a flush-valve WC or urinal."""
    return (
        f == PlumbingFixture.waterClosetFlushValve
        or f == PlumbingFixture.urinalFlushValve
    )


isFlushValveFixture = is_flush_valve_fixture


# ── Tank fill / storage / daily demand constants (Backlog W-1..W-5, T-3) ──

K_GROUND_TANK_REFILL_HOURS_DEFAULT: float = 4.0
k_ground_tank_refill_hours_default: float = K_GROUND_TANK_REFILL_HOURS_DEFAULT
kGroundTankRefillHoursDefault: float = K_GROUND_TANK_REFILL_HOURS_DEFAULT

K_ROOF_TANK_REFILL_HOURS_DEFAULT: float = 1.0
k_roof_tank_refill_hours_default: float = K_ROOF_TANK_REFILL_HOURS_DEFAULT
kRoofTankRefillHoursDefault: float = K_ROOF_TANK_REFILL_HOURS_DEFAULT

K_TANK_INLET_RESIDUAL_HEAD_M: float = 5.0
k_tank_inlet_residual_head_m: float = K_TANK_INLET_RESIDUAL_HEAD_M
kTankInletResidualHeadM: float = K_TANK_INLET_RESIDUAL_HEAD_M

K_DEFAULT_MAINS_HEAD_M: float = 10.0
k_default_mains_head_m: float = K_DEFAULT_MAINS_HEAD_M
kDefaultMainsHeadM: float = K_DEFAULT_MAINS_HEAD_M

K_GROUND_STORAGE_DAYS_DEFAULT: float = 1.0
k_ground_storage_days_default: float = K_GROUND_STORAGE_DAYS_DEFAULT
kGroundStorageDaysDefault: float = K_GROUND_STORAGE_DAYS_DEFAULT

K_ROOF_STORAGE_FRACTION_DEFAULT: float = 0.20
k_roof_storage_fraction_default: float = K_ROOF_STORAGE_FRACTION_DEFAULT
kRoofStorageFractionDefault: float = K_ROOF_STORAGE_FRACTION_DEFAULT

K_TANK_SIZE_LADDER_LITRES: list[float] = [
    250.0,
    500.0,
    650.0,
    1000.0,
    1200.0,
    2000.0,
    3000.0,
    5000.0,
    8000.0,
    10000.0,
]
k_tank_size_ladder_litres: list[float] = K_TANK_SIZE_LADDER_LITRES
kTankSizeLadderLitres: list[float] = K_TANK_SIZE_LADDER_LITRES


def standard_tank_litres(raw_litres: float) -> float:
    """Round raw_litres UP to the standard Indonesian tank size ladder."""
    for size in K_TANK_SIZE_LADDER_LITRES:
        if raw_litres <= size + 1e-9:
            return size
    if raw_litres <= 100000.0 + 1e-9:
        return math.ceil(raw_litres / 5000.0 - 1e-12) * 5000.0
    return math.ceil(raw_litres / 10000.0 - 1e-12) * 10000.0


standardTankLitres = standard_tank_litres


def daily_demand_per_person_default(o: Occupancy) -> float:
    """Default daily water demand per person (L/person/day) per occupancy class."""
    occ = Occupancy(o)
    if occ is Occupancy.private:
        return 120.0
    if occ is Occupancy.public:
        return 50.0
    return 10.0


dailyDemandPerPersonDefault = daily_demand_per_person_default


@dataclass(frozen=True, slots=True)
class DailyDemandUse:
    """One row of SNI 03-7065-2005 Tabel 1: building use, daily water use, and unit."""
    name: str
    litres: float
    unit: str


K_SNI_DAILY_DEMAND_USES: list[DailyDemandUse] = [
    DailyDemandUse(name="Rumah tinggal", litres=120.0, unit="penghuni"),
    DailyDemandUse(name="Rumah susun", litres=100.0, unit="penghuni"),
    DailyDemandUse(name="Asrama", litres=120.0, unit="penghuni"),
    DailyDemandUse(name="Ruko / rukan", litres=100.0, unit="penghuni dan pegawai"),
    DailyDemandUse(name="Kantor / pabrik", litres=50.0, unit="pegawai"),
    DailyDemandUse(name="Gedung pertunjukan / bioskop", litres=10.0, unit="kursi"),
    DailyDemandUse(name="Gedung serba guna", litres=25.0, unit="kursi"),
    DailyDemandUse(name="Restoran", litres=15.0, unit="kursi"),
    DailyDemandUse(name="Hotel berbintang", litres=250.0, unit="tempat tidur"),
    DailyDemandUse(name="Peribadatan", litres=5.0, unit="orang"),
]
k_sni_daily_demand_uses: list[DailyDemandUse] = K_SNI_DAILY_DEMAND_USES
kSniDailyDemandUses: list[DailyDemandUse] = K_SNI_DAILY_DEMAND_USES


def daily_demand_use_named(name: str | None) -> DailyDemandUse | None:
    """Return the preset named name, or None for an unknown / absent name."""
    if name is None:
        return None
    for u in K_SNI_DAILY_DEMAND_USES:
        if u.name == name:
            return u
    return None


dailyDemandUseNamed = daily_demand_use_named


@dataclass(frozen=True, slots=True)
class SniProfile(StandardsProfile):
    """SNI profile, seeded from SNI 8153:2015 research."""

    _DOC = "SNI 8153:2015"
    _ARCHIVE_URL = "https://archive.org/details/SNI81532015SistemPlambingPadaBangunanGedung"

    # SNI 8153:2015 Gambar 1 "kurva perkiraan beban" — flush-TANK branch.
    _DEMAND_TANK: tuple[tuple[float, FlowRate], ...] = (
        (0.0, FlowRate(0.0)),
        (10.0, FlowRate(0.0005)),  # 30 L/min
        (25.0, FlowRate(0.00088333)),  # 53 L/min
        (50.0, FlowRate(0.00183333)),  # 110 L/min
        (100.0, FlowRate(0.00303333)),  # 182 L/min
        (200.0, FlowRate(0.00473333)),  # 284 L/min
        (314.0, FlowRate(0.00666667)),  # 400 L/min (secondary literal)
        (500.0, FlowRate(0.00788333)),  # 473 L/min
        (1000.0, FlowRate(0.01311667)),  # 787 L/min
        (2000.0, FlowRate(0.02025)),  # 1215 L/min
        (3000.0, FlowRate(0.02723333)),  # 1634 L/min
    )

    # Gambar 1 — flush-VALVE branch.
    _DEMAND_VALVE: tuple[tuple[float, FlowRate], ...] = (
        (0.0, FlowRate(0.0)),
        (10.0, FlowRate(0.00088333)),  # 53 L/min
        (25.0, FlowRate(0.00151667)),  # 91 L/min
        (50.0, FlowRate(0.00258333)),  # 155 L/min
        (100.0, FlowRate(0.00403333)),  # 242 L/min
        (200.0, FlowRate(0.00593333)),  # 356 L/min
        (500.0, FlowRate(0.00896667)),  # 538 L/min
        (1000.0, FlowRate(0.01311667)),  # 787 L/min
        (2000.0, FlowRate(0.02025)),  # 1215 L/min
        (3000.0, FlowRate(0.02723333)),  # 1634 L/min
    )

    @property
    def name(self) -> str:
        return "SNI — Standar Nasional Indonesia"

    @property
    def revision(self) -> str:
        return (
            "SNI 8153:2015 supply values seeded 2026-06 (pressures from verbatim "
            "text; velocity/demand from secondary sources, pending official PDF). "
            "NB: SNI 8153:2025 now supersedes the 2015 edition."
        )

    # ── Pressure (water supply) ───────────────────────────────────────────

    @property
    def max_fixture_static_pressure(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure(392266.0),  # 4.0 kgf/cm² = 40 m water column
            unit="kPa",
            citation=f"{self._DOC} — practical max fixture pressure (zoning design target)",
            source_url=self._ARCHIVE_URL,
            verified=True,
            status=VerificationStatus.sniVerbatim,
            note=(
                "Design maximum ≈4 kgf/cm² (≈392 kPa), the zoning design target "
                "below the mandatory 5 kgf/cm² pressure-relief trigger "
                "(see mandatoryPressureReliefThreshold) — confirmed against the SNI "
                "8153:2015 pressure provisions."
            ),
        )

    @property
    def mandatory_pressure_relief_threshold(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure(490332.5),  # 5.0 kgf/cm² = 50 m water column
            unit="kPa",
            citation=f"{self._DOC} — mandatory pressure-relief threshold (>5 kgf/cm²)",
            source_url=self._ARCHIVE_URL,
            verified=True,
            note=(
                "Verbatim: bila tekanan air lebih dari 5 kg/cm² atau 50 m kolom air "
                "harus dilengkapi katup pelepas tekan / kran menutup sendiri / tabung "
                "udara untuk mencegah bahaya tekanan, pukulan air, dan suara pipa. "
                "Clause no. unconfirmed."
            ),
        )

    @property
    def min_residual_pressure_flush_valve(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure(98066.5),  # 1.0 kgf/cm²
            unit="kPa",
            citation=f"{self._DOC} — min pressure at direct flush valve (katup penggelontor)",
            source_url=self._ARCHIVE_URL,
            verified=True,
            note=(
                "Verbatim: tekanan pada katup penggelontor langsung sekurang-kurangnya "
                "1 kg/cm² (≈98 kPa). Clause no. unconfirmed."
            ),
        )

    @property
    def min_residual_pressure_faucet(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure(49033.25),  # 0.50 kgf/cm² = 5 m water column
            unit="kPa",
            citation=f"{self._DOC} — min pressure at fixture outlet (titik aliran keluar)",
            source_url=self._ARCHIVE_URL,
            verified=True,
            note=(
                "Verbatim: tekanan minimum pada setiap saat di titik aliran keluar "
                "unit alat plambing adalah 0,50 kg/cm² atau 5 m kolom air (≈49 kPa). "
                "Clause no. unconfirmed."
            ),
        )

    # ── Velocity ──────────────────────────────────────────────────────────

    @property
    def max_supply_velocity(self) -> StandardValue[Velocity]:
        return StandardValue(
            Velocity(2.0),
            unit="m/s",
            citation="SNI 03-7065-2005 — max water velocity in supply pipes",
            source_url=self._ARCHIVE_URL,
            verified=True,
            status=VerificationStatus.sniVerbatim,
            note=(
                "Design velocity range 0,9–2,0 m/detik; 2,0 m/s is the maximum "
                "(>2 m/s → water hammer / noise) per SNI 03-7065-2005, on the "
                "Noerbambang/Morimura basis — confirmed across the Indonesian "
                "plumbing literature."
            ),
        )

    @property
    def max_drain_velocity(self) -> StandardValue[Velocity]:
        return StandardValue(
            Velocity(3.0),
            unit="m/s",
            citation="general plumbing practice (NOT an SNI 8153:2015 clause)",
            verified=False,
            status=VerificationStatus.notAnSniClause,
            note=(
                "SNI 8153:2015 sizes building drains by slope (kemiringan) and "
                "fixture-unit loading, not an explicit velocity cap. 3,0 m/s is a "
                "general-practice upper bound; self-cleansing minimum ≈0,6 m/s. "
                "Replace if an explicit SNI drainage velocity limit is confirmed."
            ),
        )

    # ── Demand (fixture units → flow) ─────────────────────────────────────

    @property
    def demand_method(self) -> StandardValue[str]:
        return StandardValue(
            "UBAP (unit beban alat plambing) + kurva perkiraan beban (Hunter curve)",
            unit="method",
            citation=f"{self._DOC} — demand-estimation method",
            source_url=self._ARCHIVE_URL,
            verified=True,
            note=(
                "SNI 8153:2015 prescribes the fixture-unit (UBAP) + Hunter demand "
                "curve method (Noerbambang & Morimura; UPC 2012 basis); it supersedes "
                "SNI 03-6481-2000 & 03-7065-2005. The METHOD is confirmed; the curve "
                "point VALUES and the UBAP table below are secondary / chart read-offs "
                "and remain UNVERIFIED."
            ),
        )

    def fixture_unit_load(
        self,
        fixture: PlumbingFixture,
        occupancy: Occupancy = Occupancy.private,
    ) -> float:
        fix = PlumbingFixture(fixture)
        occ = Occupancy(occupancy)
        if fix is PlumbingFixture.waterClosetFlushValve:
            return 6.0 if occ is Occupancy.private else 10.0
        if fix is PlumbingFixture.waterClosetFlushTank:
            return 3.5 if occ is Occupancy.assembly else 2.5
        if fix is PlumbingFixture.urinalFlushTank:
            return 3.0 if occ is Occupancy.assembly else 2.0
        if fix is PlumbingFixture.urinalFlushValve:
            return 6.0 if occ is Occupancy.assembly else 5.0
        if fix is PlumbingFixture.lavatory:
            return 1.0
        if fix is PlumbingFixture.shower:
            return 2.0
        if fix is PlumbingFixture.bathtub:
            return 4.0
        if fix is PlumbingFixture.kitchenSink:
            return 2.0
        if fix is PlumbingFixture.hoseBibb:
            return 2.5
        raise ValueError(f"Unknown fixture: {fixture!r}")

    def probable_flow_for_fixture_units(
        self,
        fixture_units: float,
        system: FlushSystem = FlushSystem.flushTank,
    ) -> FlowRate:
        sys = FlushSystem(system)
        curve = self._DEMAND_VALVE if sys is FlushSystem.flushValve else self._DEMAND_TANK
        if fixture_units <= curve[0][0]:
            return curve[0][1]
        if fixture_units >= curve[-1][0]:
            x_lo, y_lo = curve[-2]
            x_hi, y_hi = curve[-1]
            slope = (y_hi.cubic_meters_per_second - y_lo.cubic_meters_per_second) / (x_hi - x_lo)
            return FlowRate(y_hi.cubic_meters_per_second + slope * (fixture_units - x_hi))
        for i in range(1, len(curve)):
            x_hi, y_hi = curve[i]
            if fixture_units <= x_hi:
                x_lo, y_lo = curve[i - 1]
                t = (fixture_units - x_lo) / (x_hi - x_lo)
                return FlowRate(
                    y_lo.cubic_meters_per_second
                    + t * (y_hi.cubic_meters_per_second - y_lo.cubic_meters_per_second)
                )
        return curve[-1][1]

    def demand_curve_exceeded(
        self,
        fixture_units: float,
        system: FlushSystem = FlushSystem.flushTank,
    ) -> bool:
        """True when fixture_units lies beyond the last charted point (3000 UBAP)."""
        sys = FlushSystem(system)
        curve = self._DEMAND_VALVE if sys is FlushSystem.flushValve else self._DEMAND_TANK
        return fixture_units > curve[-1][0]

    demandCurveExceeded = demand_curve_exceeded

    # ── Material properties ───────────────────────────────────────────────

    def hazen_williams_c(self, material: PipeMaterial) -> float:
        mat = PipeMaterial(material)
        if mat is PipeMaterial.pvc:
            return 150.0
        if mat is PipeMaterial.hdpe:
            return 150.0
        if mat is PipeMaterial.copper:
            return 135.0
        if mat is PipeMaterial.galvanizedIron:
            return 120.0
        if mat is PipeMaterial.ductileIron:
            return 130.0
        if mat is PipeMaterial.steel:
            return 120.0
        raise ValueError(f"Unknown material: {material!r}")

    def absolute_roughness(self, material: PipeMaterial) -> Roughness:
        mat = PipeMaterial(material)
        if mat in (PipeMaterial.pvc, PipeMaterial.hdpe, PipeMaterial.copper):
            return Roughness(1.5e-6)
        if mat is PipeMaterial.galvanizedIron:
            return Roughness(1.5e-4)
        if mat is PipeMaterial.ductileIron:
            return Roughness(2.5e-4)
        if mat is PipeMaterial.steel:
            return Roughness(4.5e-5)
        raise ValueError(f"Unknown material: {material!r}")

    # ── Provenance checklist properties ───────────────────────────────────

    @property
    def urinal_flush_valve_loads(self) -> StandardValue[str]:
        return StandardValue(
            "urinal, flush valve: UBAP 5 (private / public), 6 (assembly); "
            "DFU 4; min 98 kPa (flush valve)",
            unit="table",
            citation=(
                "UPC 2012 Table 610.3 / IPC Table 709.1 — urinal with "
                "flushometer (NOT a confirmed SNI 8153 Tabel 3 row)"
            ),
            status=VerificationStatus.notAnSniClause,
            note=(
                "A flush-valve urinal loads 5 UBAP (6 in assembly; private "
                "takes the public figure, never below) and 4 DFU, and is a "
                "flush-valve node: the valve branch of the demand curve and the "
                "1 kgf/cm² (98 kPa) minimum apply. Confirm against SNI 8153 "
                "Tabel 3."
            ),
        )

    @property
    def urinalFlushValveLoads(self) -> StandardValue[str]:
        return self.urinal_flush_valve_loads

    @property
    def tank_fill_basis(self) -> StandardValue[Any]:
        return StandardValue(
            f"refill time: ground tank {K_GROUND_TANK_REFILL_HOURS_DEFAULT} h, roof tank "
            f"{K_ROOF_TANK_REFILL_HOURS_DEFAULT} h; tank inlet residual "
            f"{K_TANK_INLET_RESIDUAL_HEAD_M} m; mains head at the meter "
            f"{K_DEFAULT_MAINS_HEAD_M} m (default)",
            unit="table",
            citation=(
                "tank fill rate = capacity / refill time; float-valve inlet "
                "residual; PDAM mains pressure (NOT SNI 8153 figures)"
            ),
            status=VerificationStatus.notAnSniClause,
            note=(
                "A tank fills at its capacity / refill time (default ground "
                "4 h, roof 1 h, editable per tank): the meter feed of a ground "
                "tank and the transfer pipework / pump of a roof tank are sized on "
                "it. The tank inlet (float valve) needs 5 m residual; the mains at "
                "the meter is assumed 10 m unless the utility figure is entered. "
                "Confirm against the project brief and the PDAM."
            ),
        )

    @property
    def tankFillBasis(self) -> StandardValue[Any]:
        return self.tank_fill_basis

    @property
    def tank_storage_targets(self) -> StandardValue[Any]:
        return StandardValue(
            f"auto tank capacity: ground {K_GROUND_STORAGE_DAYS_DEFAULT} day(s) of the "
            f"daily demand, roof tank {K_ROOF_STORAGE_FRACTION_DEFAULT * 100} % of it "
            "(a system's only tank: the ground target); rounded up to 250 / 500 "
            "/ 650 / 1000 / 1200 / 2000 / 3000 / 5000 / 8000 / 10 000 L, then 5 m3 "
            "to 100 m3, then 10 m3 steps",
            unit="table",
            citation=(
                "storage targets and standard tank sizes (design policy, NOT "
                "SNI figures)"
            ),
            status=VerificationStatus.notAnSniClause,
            note=(
                "A domestic tank with no capacity entered is sized from its "
                "share of the daily demand (fixture units it serves among tanks "
                "of its role) x its target, rounded up to the ladder; an entered "
                "capacity always wins. Both targets are editable on the Building "
                "page. Confirm against the project brief."
            ),
        )

    @property
    def tankStorageTargets(self) -> StandardValue[Any]:
        return self.tank_storage_targets

    @property
    def daily_demand_per_person_table(self) -> StandardValue[Any]:
        return StandardValue(
            "daily demand per person: occupancy defaults private (rumah tinggal) "
            "120, public (kantor) 50, assembly (gedung pertunjukan, per seat) 10; "
            "building-use presets rumah susun 100, asrama 120, ruko / rukan 100, "
            "gedung serba guna 25, restoran 15, hotel berbintang 250, peribadatan "
            "5 L/unit/day",
            unit="L/person/day",
            citation=(
                "SNI 03-7065-2005 Tabel 1 as quoted in secondary sources; "
                "hospital row omitted (sources disagree)"
            ),
            status=VerificationStatus.notAnSniClause,
            note=(
                "Daily demand = population x litres per person per day (the "
                "occupancy default, editable per project); the water reserve is "
                "the domestic storage / the daily demand, in days. The population is entered by the "
                "engineer and never derived. Confirm the per-person figures "
                "against SNI 03-7065 and the project brief."
            ),
        )

    @property
    def dailyDemandPerPersonTable(self) -> StandardValue[Any]:
        return self.daily_demand_per_person_table

    @property
    def water_heater_fixture_demand(self) -> StandardValue[Any]:
        return StandardValue(
            "apartment: LAV 2, bath 20, kitchen sink 10, shower 30 gal/h, demand "
            "0.30, storage 1.25; office: LAV 6, kitchen sink 20, shower 30 gal/h, "
            "demand 0.30, storage 2.00; 60 °C stored, 25 °C inlet, η 0.98",
            unit="table",
            citation=(
                "ASHRAE HVAC Applications, Service Water Heating — hot water "
                "demand per fixture (water heater sizing; NOT an SNI 03-7065 "
                "clause)"
            ),
            status=VerificationStatus.notAnSniClause,
            note=(
                "Water heater recovery = Σ fixture gal/h x demand factor; "
                "storage = recovery x storage-capacity factor (rounded up to "
                "50..2000 L); element kW = recovery L/h x 4.186 x (60 - 25) / "
                "3600 / 0.98 (rounded up to 1.5..36 kW). Private occupancy reads "
                "the apartment column, public / assembly the office column. "
                "Confirm against SNI 03-7065 / ASHRAE."
            ),
        )

    @property
    def waterHeaterFixtureDemand(self) -> StandardValue[Any]:
        return self.water_heater_fixture_demand

    @property
    def dual_supply_fixture_unit_factor(self) -> StandardValue[float]:
        return StandardValue(
            0.75,
            unit="x UBAP",
            citation=(
                "UPC 610.3 / Noerbambang-Morimura — separate hot & cold "
                "loads = 3/4 of the fixture total (NOT an SNI 8153 figure)"
            ),
            status=VerificationStatus.notAnSniClause,
            note=(
                "A fixture fed by BOTH cold and hot water loads 0.75 x its total "
                "UBAP onto each supply (general practice — confirm vs SNI 8153). "
                "A water heater's cold feed carries its hot draw, and the cold "
                "main upstream carries each fixture's total once."
            ),
        )

    @property
    def dualSupplyFixtureUnitFactor(self) -> StandardValue[float]:
        return self.dual_supply_fixture_unit_factor

    @property
    def verify_checklist(self) -> list[StandardValue[Any]]:
        candidates: list[StandardValue[Any]] = [
            self.max_fixture_static_pressure,
            StandardValue(
                "fixture-unit → flow demand curve (Hunter / Noerbambang)",
                unit="table",
                citation=f"{self._DOC} — demand curve (Noerbambang-Morimura / Hunter)",
                source_url=self._ARCHIVE_URL,
                verified=True,
                status=VerificationStatus.sniVerbatim,
            ),
            self.max_supply_velocity,
            self.max_drain_velocity,
            self.mandatory_pressure_relief_threshold,
            self.min_residual_pressure_flush_valve,
            self.min_residual_pressure_faucet,
            self.urinal_flush_valve_loads,
            self.water_heater_fixture_demand,
            self.tank_fill_basis,
            self.daily_demand_per_person_table,
            self.tank_storage_targets,
            StandardValue(
                0.9,
                unit="C",
                citation="Rational method — storm runoff coefficient (impervious roof)",
                verified=True,
                status=VerificationStatus.sniVerbatim,
                note=(
                    "Runoff coefficient C ≈ 0.90 for an impervious (flat) roof is the "
                    "standard rational-method value (Q = C·i·A; flat roof 0.90, "
                    "inclined ~1.0, asphalt/concrete ~0.95). Surface-dependent — the "
                    "engineer picks C per the actual catchment surface."
                ),
            ),
            StandardValue(
                0.005,
                unit="m/m",
                citation="general self-cleansing minimum (NOT an SNI 8153 figure)",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Min-slope advisory, judged PER PIPE SIZE: ≤ DN65 "
                    "needs 2 % (1:50), DN75–DN150 1 % (1:100), only ≥ DN200 mains "
                    "0.5 % (1:200) — IPC 704.1 / UPC 708 practice, consistent with "
                    "the SNI 8153 1 % / 2 % laid slopes. General practice — confirm "
                    "vs SNI 8153."
                ),
            ),
            StandardValue(
                4.9,
                unit="m",
                citation=(
                    "IPC Table 909.1 — trap-arm developed length "
                    "(NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Trap-arm advisory: the developed length from each "
                    "fixture to its first vented point (vent / stack) is judged "
                    "against DN32 1.5 m, DN40 1.8 m, DN50 2.4 m, DN75 3.7 m, "
                    "DN100+ 4.9 m (IPC 909.1). General practice — confirm vs SNI 8153."
                ),
            ),
            StandardValue(
                8.0,
                unit="DFU",
                citation="UPC Table 703.2 — vent capacity (NOT an SNI 8153 figure)",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Vent sizing: DN32 ≤ 1 DFU, DN40 ≤ 8, DN50 ≤ 24, "
                    "DN65 ≤ 48, DN75 ≤ 84, DN100 ≤ 256, DN125 ≤ 600, DN150 ≤ 1380, "
                    "and never smaller than ½ the drain it serves (IPC 906.2) nor "
                    "DN32. Confirm vs the SNI 8153 vent table."
                ),
            ),
            StandardValue(
                36.6,
                unit="m",
                citation=(
                    "UPC Table 703.2 — vent maximum developed length "
                    "(NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Vent stack length: a vent stack is raised until its "
                    "developed length is within DN32 13.7 m, DN40 18.3 m, DN50 "
                    "36.6 m, DN65 54.9 m, DN75 64.6 m, DN100 91.4 m, DN125 "
                    "118.9 m, DN150 155.4 m. Confirm vs the SNI 8153 vent table."
                ),
            ),
            StandardValue(
                2.0,
                unit="WC",
                citation=(
                    "IPC Table 710.1(2) footnote — water closets on a 3 in drain "
                    "(NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A DN75 horizontal branch carries at most 2 water closets and a "
                    "DN75 stack at most 6; beyond that the drain is floored at DN100. "
                    "Indonesian practice commonly lays DN100 anyway — "
                    "confirm vs SNI 8153."
                ),
            ),
            StandardValue(
                50.0,
                unit="mm",
                citation=(
                    "IPC Table 709.1 / 1002 — floor-drain / shower / urinal trap "
                    "(NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A floor drain, shower or urinal has a 2 in (DN50) trap; every "
                    "drain downstream of one is floored at DN50 — a drain is never "
                    "smaller than the trap it serves. Confirm vs SNI 8153."
                ),
            ),
            StandardValue(
                50.0,
                unit="mm",
                citation=(
                    "IPC 712.4.1 / UPC 710 — sewage-ejector force main minimum "
                    "(NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A sewage pump / ejector passes 2 in solids, so its discharge "
                    "(force main) is floored at DN50 whatever the DFU table gives a "
                    "small pit; a duplex set's standby leg is sized like its duty "
                    "leg. Confirm vs SNI 8153."
                ),
            ),
            StandardValue(
                "min(soil stack, vent stack)",
                unit="DN",
                citation=(
                    "IPC 908.2 / 914.2, UPC 908 — relief / yoke vent size "
                    "(NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A relief (yoke) vent tying a soil stack to its parallel vent "
                    "stack is sized no smaller than the smaller of the soil stack "
                    "(at that storey) and the vent stack, whatever its DFU share. "
                    "Confirm vs SNI 8153."
                ),
            ),
            self.dual_supply_fixture_unit_factor,
            StandardValue(
                55.0,
                unit="C",
                citation="WHO / HSE ACoP L8 / ASHRAE 188 — anti-Legionella temperatures",
                verified=True,
                status=VerificationStatus.sniVerbatim,
                note=(
                    "Store hot water ≥ 60 °C and distribute so ≥ 55 °C reaches the "
                    "outlet/return; cold < 20 °C (Legionella proliferates 20–45 °C). "
                    "Confirmed against WHO / HSE ACoP L8 / ASHRAE 188 guidance."
                ),
            ),
            StandardValue(
                3000.0,
                unit="UBAP",
                citation=(
                    "demand curve beyond 3000 UBAP — linear extrapolation of "
                    "the last charted segment (NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "SNI 8153 Gambar 1 is charted to 3000 UBAP. Above it the "
                    "probable flow is extrapolated linearly on the 2000–3000 UBAP "
                    "slope (≈ 6.98e-3 L/s per UBAP) instead of clamping flat; every "
                    "edge carrying such a load is flagged for engineer review."
                ),
            ),
            StandardValue(
                75.0,
                unit="mm",
                citation=(
                    "UPC/IPC — minimum drain size carrying a water closet "
                    "(NOT an SNI 8153 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A drainage branch or stack that carries a water closet is "
                    "never sized below DN75 (UPC/IPC ≥ 3 in), whatever its DFU count. "
                    "Indonesian practice commonly lays DN100 for a closet — confirm "
                    "against SNI 8153."
                ),
            ),
            StandardValue(
                1210.0,
                unit="kPa",
                citation=(
                    "NFPA 13 — standard-pressure component rating 175 psi "
                    "(NOT an SNI 03-3989 / 03-1745 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A fire pump whose churn (shut-off, 140 % of the rated head) "
                    "pressure exceeds 1210 kPa (175 psi) over-pressures standard "
                    "listed sprinkler / hydrant components: upsize the index pipe "
                    "or zone the system. Judge-only. Confirm vs SNI 03-3989 / "
                    "03-1745."
                ),
            ),
            StandardValue(
                2413.0,
                unit="kPa",
                citation=(
                    "NFPA 14 7.2.1.1 — maximum pressure at any point of a "
                    "standpipe system 350 psi (SNI 03-1745 follows NFPA 14; not "
                    "confirmed verbatim)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A hydrant standpipe whose pump churn (shut-off, 140 % of the "
                    "rated head) exceeds 2413 kPa (350 psi) at any point must be "
                    "split into vertical pressure zones. Judge-only. Confirm vs "
                    "SNI 03-1745."
                ),
            ),
            StandardValue(
                1600.0,
                unit="kPa",
                citation=(
                    "Fire pipework pressure classes: standard <= 1210 kPa "
                    "(175 psi), PN16 <= 1600 kPa, PN25 <= 2413 kPa (350 psi); "
                    "pressure-regulating hose valve set 690 kPa (NFPA 14; NOT "
                    "confirmed vs SNI 03-1745)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "The churn pressure at the pump discharge sets the class of "
                    "the fire pipe, valves and fittings downstream of the pump; "
                    "above 2413 kPa the standpipe must be zoned. A hose outlet whose "
                    "static exceeds 1207 kPa is designated a pressure-regulating "
                    "hose valve set to 690 kPa residual. Confirm vs SNI 03-1745 and "
                    "the product listings."
                ),
            ),
            StandardValue(
                30.0,
                unit="min",
                citation=(
                    "NFPA 14 9.2 / NFPA 13 — fire-water reserve duration: "
                    "standpipe 30 min, light-hazard sprinkler 30 min (ordinary "
                    "60, extra 90) (NOT confirmed vs SNI 03-1745 / 03-3989)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A fire tank must hold the governing fire system's rated "
                    "demand flow for the required duration (V = Q x t). Judge-only: "
                    "a set capacity below it warns, an unset capacity states the "
                    "requirement. Confirm the durations vs SNI 03-1745 / 03-3989."
                ),
            ),
            StandardValue(
                30.0,
                unit="min",
                citation=(
                    "NFPA 14 / NFPA 20 break-tank practice — a fire zone "
                    "break tank holds 30 min of the relay pump's rated flow, "
                    "refilled automatically at least at that flow (NOT confirmed "
                    "vs SNI 03-1745)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A designed fire zone draws from a break tank the zone below "
                    "fills: required capacity = the upper zone pump's rated flow x "
                    "30 min, required fill flow = that rated flow; the lower pump "
                    "is rated on max(own zone, the fill). Judge-only on the entered "
                    "capacity (never auto-sized). Confirm vs SNI 03-1745."
                ),
            ),
            StandardValue(
                25.0,
                unit="mm",
                citation="NFPA 13 — minimum steel sprinkler pipe size (1 in.)",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Every drawn sprinkler pipe is sized no smaller than 25 mm (1 in). "
                    "General practice (NFPA 13), not an SNI 03-3989-2000 clause."
                ),
            ),
            StandardValue(
                65.0,
                unit="mm",
                citation="Hydrant run minimum = Class I 65 mm landing-valve size",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A horizontal hydrant run feeding a 65 mm (2-1/2 in) Class I hose "
                    "connection is sized no smaller than 65 mm. Follows from the "
                    "outlet size (general practice), not an SNI 03-1745-2000 clause. "
                    "The vertical standpipe takes the SNI 100 mm minimum."
                ),
            ),
            StandardValue(
                6.31,
                unit="L/s",
                citation=(
                    "NFPA 14 Class II hose-station flow 100 gpm; a hose-reel-"
                    "only system is rated as Class II (NOT an SNI 03-1745 figure)"
                ),
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A fire system whose only drawn outlets are hose reels is an "
                    "occupant hose-station (Class II) system: 100 gpm (6.31 L/s) "
                    "with no addition per riser, 450 kPa at the topmost outlet. Any "
                    "drawn hydrant box keeps the Class I 500 gpm / 690 kPa basis. "
                    "Confirm the hose-reel basis vs SNI 03-1745."
                ),
            ),
            StandardValue(
                40.0,
                unit="mm",
                citation="Class II hose-station run 40 mm / riser 50 mm (NFPA 14)",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A hose-reel-only (Class II) system floors its runs at the 40 mm "
                    "hose-station size and its risers at 50 mm, not the Class I "
                    "65 mm / 100 mm. General practice, not an SNI 03-1745 clause."
                ),
            ),
            StandardValue(
                100.0,
                unit="mm",
                citation="Fire-department connection (FDC) inlet pipe minimum",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "The FDC inlet pipe is sized on the system design flow the "
                    "brigade pumps in and never below 100 mm (4 in). NFPA 14 / "
                    "general practice, not an SNI 03-1745-2000 clause."
                ),
            ),
            StandardValue(
                1.2,
                unit="m",
                citation="Hydrant-box landing valve height above finished floor",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Standpipe static lift = top-floor elevation - pump-datum floor "
                    "+ 1.2 m outlet height (typical 0.9-1.5 m). General practice, not "
                    "an SNI clause."
                ),
            ),
            StandardValue(
                0.85,
                unit="x eta",
                citation="Fire-pump efficiency at 150 % flow relative to rated",
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A centrifugal pump at 150 % flow runs past its best-efficiency "
                    "point; the overload-point shaft power uses eta x 0.85, so the "
                    "motor is checked against the overload point (NFPA 20: no motor "
                    "overload anywhere on the curve). Representative, not a certified "
                    "pump curve."
                ),
            ),
        ]
        return [v for v in candidates if v.is_unverified]
