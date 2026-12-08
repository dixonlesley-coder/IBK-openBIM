"""US / International Standards Profile (IPC 2021 / ASHRAE 62.1 / NEC / NFPA 70).

Provides pluggable implementations of:
  - ``IpcWaterDrainageProfile(StandardsProfile)``
  - ``Ashrae62VentilationProfile(VentilationStandardsProfile)``
  - ``NecElectricalProfile(ElectricalStandardsProfile)``
  - ``StandardsBundle`` + ``STANDARDS_PROFILES`` + ``get_standards_bundle(profile_id)``

Every published/adapted engineering parameter is provenance-tagged via
``StandardValue(value, unit=..., citation=..., verified=..., status=..., note=...)``
with an honest ``verify_checklist`` for engineer confirmation before permit
submission.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from ..units import Current, FlowRate, Pressure, Resistance, Roughness, Velocity, Voltage
from .profile import (
    ElectricalStandardsProfile,
    StandardValue,
    StandardsProfile,
    VentilationStandardsProfile,
    VerificationStatus,
)
from .puil import (
    BreakerClass,
    BreakerCurve,
    CableInstallMethod,
    ConductorInsulation,
    ConductorMaterial,
    CopperBarSize,
    PuilProfile,
    RefMethod,
)
from .sni import FlushSystem, Occupancy, PipeMaterial, PlumbingFixture, SniProfile
from .ventilation import GrilleApplication, RoomType, SniVentilationProfile, room_type_label

_GPM_TO_M3_PER_S = 6.30901964e-5


@dataclass(frozen=True, slots=True)
class IpcWaterDrainageProfile(StandardsProfile):
    """US IPC 2021 / ASPE plumbing & water-supply profile."""

    _DOC = "IPC 2021 (International Plumbing Code)"

    # IPC 2021 Table E103.3(3) — Hunter demand curve (flush-TANK branch, GPM -> m3/s).
    _DEMAND_TANK: tuple[tuple[float, FlowRate], ...] = (
        (0.0, FlowRate(0.0)),
        (1.0, FlowRate(3.0 * _GPM_TO_M3_PER_S)),
        (3.0, FlowRate(6.5 * _GPM_TO_M3_PER_S)),
        (5.0, FlowRate(9.4 * _GPM_TO_M3_PER_S)),
        (10.0, FlowRate(14.6 * _GPM_TO_M3_PER_S)),
        (20.0, FlowRate(22.6 * _GPM_TO_M3_PER_S)),
        (30.0, FlowRate(29.0 * _GPM_TO_M3_PER_S)),
        (50.0, FlowRate(39.2 * _GPM_TO_M3_PER_S)),
        (100.0, FlowRate(59.0 * _GPM_TO_M3_PER_S)),
        (200.0, FlowRate(92.0 * _GPM_TO_M3_PER_S)),
        (300.0, FlowRate(121.0 * _GPM_TO_M3_PER_S)),
        (500.0, FlowRate(170.0 * _GPM_TO_M3_PER_S)),
        (1000.0, FlowRate(208.0 * _GPM_TO_M3_PER_S)),
        (2000.0, FlowRate(326.0 * _GPM_TO_M3_PER_S)),
        (3000.0, FlowRate(433.0 * _GPM_TO_M3_PER_S)),
    )

    # IPC 2021 Table E103.3(3) — Hunter demand curve (flushometer-VALVE branch, GPM -> m3/s).
    _DEMAND_VALVE: tuple[tuple[float, FlowRate], ...] = (
        (0.0, FlowRate(0.0)),
        (5.0, FlowRate(22.0 * _GPM_TO_M3_PER_S)),
        (10.0, FlowRate(27.0 * _GPM_TO_M3_PER_S)),
        (20.0, FlowRate(35.0 * _GPM_TO_M3_PER_S)),
        (30.0, FlowRate(42.0 * _GPM_TO_M3_PER_S)),
        (50.0, FlowRate(53.1 * _GPM_TO_M3_PER_S)),
        (100.0, FlowRate(74.0 * _GPM_TO_M3_PER_S)),
        (200.0, FlowRate(102.0 * _GPM_TO_M3_PER_S)),
        (300.0, FlowRate(124.0 * _GPM_TO_M3_PER_S)),
        (500.0, FlowRate(160.0 * _GPM_TO_M3_PER_S)),
        (1000.0, FlowRate(208.0 * _GPM_TO_M3_PER_S)),
        (2000.0, FlowRate(326.0 * _GPM_TO_M3_PER_S)),
        (3000.0, FlowRate(433.0 * _GPM_TO_M3_PER_S)),
    )

    @property
    def name(self) -> str:
        return "IPC 2021 — International Plumbing Code (US)"

    @property
    def revision(self) -> str:
        return (
            "IPC 2021 / ASPE Plumbing Engineering Design Handbook "
            "(WSFU/DFU, 80 psi max static, 15–20 psi min residual, 8 ft/s max velocity)"
        )

    # ── Pressure (water supply) ───────────────────────────────────────────

    @property
    def max_fixture_static_pressure(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure.kilo_pascals(551.6),  # 80 psi = 551.58 kPa
            unit="kPa",
            citation=f"{self._DOC} §604.8 — maximum static water pressure at fixtures (80 psi = 551.6 kPa)",
            verified=True,
            status=VerificationStatus.sniVerbatim,
            note=(
                "IPC 2021 Section 604.8 requires an approved water-pressure reducing "
                "valve with strainer whenever static water pressure exceeds 80 psi (551.6 kPa)."
            ),
        )

    @property
    def mandatory_pressure_relief_threshold(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure.kilo_pascals(551.6),  # 80 psi = 551.58 kPa
            unit="kPa",
            citation=f"{self._DOC} §604.8 / §607.3 — mandatory PRV & relief threshold (> 80 psi / 551.6 kPa)",
            verified=True,
            status=VerificationStatus.sniVerbatim,
            note=(
                "IPC 2021 Section 604.8 mandates a PRV when static pressure exceeds "
                "80 psi (551.6 kPa), paired with thermal expansion control per §607.3."
            ),
        )

    @property
    def min_residual_pressure_flush_valve(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure.kilo_pascals(137.9),  # 20 psi = 137.9 kPa (Table 604.3 flushometer range 15–25 psi)
            unit="kPa",
            citation=f"{self._DOC} Table 604.3 — min flowing pressure at flushometer valve (20 psi = 137.9 kPa)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "IPC 2021 Table 604.3 specifies 15–25 psi (103–172 kPa) depending on "
                "flushometer valve type (15 psi urinal / blowout, 25 psi standard WC; "
                "20 psi = 137.9 kPa nominal design target). Confirm against fixture/valve submittal."
            ),
        )

    @property
    def min_residual_pressure_faucet(self) -> StandardValue[Pressure]:
        return StandardValue(
            Pressure.kilo_pascals(103.4),  # 15 psi = 103.4 kPa (15–20 psi IPC residual band)
            unit="kPa",
            citation=f"{self._DOC} Table 604.3 — min fixture residual pressure (15 psi = 103.4 kPa)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "IPC 2021 Table 604.3 sets minimum flowing pressure at 8 psi for basic "
                "lavatory/sink faucets and 15–20 psi (103–138 kPa) for showers, bathtubs, "
                "hose bibbs, and flushometer-tank toilets. 15 psi (103.4 kPa) applied as "
                "the project fixture residual floor."
            ),
        )

    # ── Velocity ──────────────────────────────────────────────────────────

    @property
    def max_supply_velocity(self) -> StandardValue[Velocity]:
        return StandardValue(
            Velocity(2.44),  # 8 ft/s = 2.4384 m/s
            unit="m/s",
            citation=f"{self._DOC} §604.5 / ASPE — max cold-water supply velocity (8 ft/s = 2.44 m/s)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "US plumbing practice (ASPE / Copper Development Association / IPC §604.5 "
                "erosion-noise limits) caps cold-water supply velocity at 8 ft/s (2.44 m/s) "
                "and recommends 4–5 ft/s (1.2–1.5 m/s) for hot water."
            ),
        )

    @property
    def max_drain_velocity(self) -> StandardValue[Velocity]:
        return StandardValue(
            Velocity(3.05),  # 10 ft/s = 3.048 m/s
            unit="m/s",
            citation=f"{self._DOC} §704.1 / ASPE — sanitary drain velocity cap (10 ft/s = 3.05 m/s)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "IPC 2021 §704.1 sizes drains by Table 709.1 DFU & Table 704.1 slope "
                "(1/4 in/ft = 2% for ≤2.5 in, 1/8 in/ft = 1% for 3–6 in); ASPE limits "
                "gravity drain velocity to ~10 ft/s (3.05 m/s) with ≥2 ft/s (0.61 m/s) self-cleansing."
            ),
        )

    # ── Demand (WSFU / DFU) ───────────────────────────────────────────────

    @property
    def demand_method(self) -> StandardValue[str]:
        return StandardValue(
            "IPC 2021 WSFU (Water Supply Fixture Units) + Table E103.3(3) Hunter Curve",
            unit="method",
            citation=f"{self._DOC} Appendix E (§E103.3) — WSFU & probable demand curve",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "IPC 2021 Appendix E Table E103.3(2) assigns WSFU loads per fixture and "
                "Table E103.3(3) converts total WSFU to probable GPM demand (separate "
                "flush-tank and flushometer-valve branches)."
            ),
        )

    @property
    def wsfu_dfu_table_provenance(self) -> StandardValue[str]:
        return StandardValue(
            "IPC 2021 Table E103.3(2) WSFU + Table 709.1 DFU fixture-unit schedule",
            unit="table",
            citation=f"{self._DOC} Table E103.3(2) (WSFU) & Table 709.1 (DFU)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "WSFU loads (WC flush valve 6/10, WC tank 2.2/3.0, lavatory 0.7/1.0, "
                "shower 1.4/2.5, bathtub 1.4/4.0, kitchen sink 1.4/2.5) and DFU loads "
                "(WC 3/4, lavatory 1, shower 2, bathtub 2, kitchen sink 2, urinal 2) "
                "adapted for project sizing; confirm against AHJ local amendments."
            ),
        )

    @property
    def dual_supply_fixture_unit_factor(self) -> StandardValue[float]:
        return StandardValue(
            0.75,
            unit="× WSFU",
            citation=f"{self._DOC} Appendix E §E103.3 — 75% separate hot/cold WSFU split",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "Per IPC Appendix E / Hunter practice, fixtures served by both hot and "
                "cold water load 0.75 × total WSFU onto each branch."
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
            return 3.0 if occ is Occupancy.assembly else 2.2
        if fix is PlumbingFixture.urinalFlushTank:
            return 3.0 if occ is Occupancy.assembly else 2.0
        if fix is PlumbingFixture.urinalFlushValve:
            if occ is Occupancy.assembly:
                return 6.0
            return 4.0 if occ is Occupancy.private else 5.0
        if fix is PlumbingFixture.lavatory:
            return 0.7 if occ is Occupancy.private else 1.0
        if fix is PlumbingFixture.shower:
            return 1.4 if occ is Occupancy.private else 2.5
        if fix is PlumbingFixture.bathtub:
            return 1.4 if occ is Occupancy.private else 4.0
        if fix is PlumbingFixture.kitchenSink:
            return 1.4 if occ is Occupancy.private else 2.5
        if fix is PlumbingFixture.hoseBibb:
            return 2.5
        raise ValueError(f"Unknown fixture: {fixture!r}")

    def drainage_fixture_unit(
        self,
        fixture: PlumbingFixture | None,
        occupancy: Occupancy = Occupancy.private,
    ) -> float:
        """IPC 2021 Table 709.1 Drainage Fixture Units (DFU)."""
        if fixture is None:
            return 2.0
        fix = PlumbingFixture(fixture)
        occ = Occupancy(occupancy)
        if fix in (PlumbingFixture.waterClosetFlushValve, PlumbingFixture.waterClosetFlushTank):
            return 3.0 if occ is Occupancy.private else 4.0
        if fix in (PlumbingFixture.urinalFlushTank, PlumbingFixture.urinalFlushValve):
            return 2.0
        if fix is PlumbingFixture.lavatory:
            return 1.0
        if fix in (PlumbingFixture.shower, PlumbingFixture.bathtub, PlumbingFixture.kitchenSink):
            return 2.0
        if fix is PlumbingFixture.hoseBibb:
            return 2.0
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
        sys = FlushSystem(system)
        curve = self._DEMAND_VALVE if sys is FlushSystem.flushValve else self._DEMAND_TANK
        return fixture_units > curve[-1][0]

    demandCurveExceeded = demand_curve_exceeded

    # ── Material properties ───────────────────────────────────────────────

    def hazen_williams_c(self, material: PipeMaterial) -> float:
        mat = PipeMaterial(material)
        if mat in (PipeMaterial.pvc, PipeMaterial.hdpe):
            return 150.0
        if mat is PipeMaterial.copper:
            return 140.0  # ASPE Type L/K copper C=140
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

    @property
    def verify_checklist(self) -> list[StandardValue[Any]]:
        candidates: list[StandardValue[Any]] = [
            self.demand_method,
            self.wsfu_dfu_table_provenance,
            self.min_residual_pressure_flush_valve,
            self.min_residual_pressure_faucet,
            self.max_supply_velocity,
            self.max_drain_velocity,
            self.dual_supply_fixture_unit_factor,
            StandardValue(
                0.02,
                unit="m/m",
                citation=f"{self._DOC} Table 704.1 — minimum horizontal drainage slope (1/4 in/ft ≤ DN65, 1/8 in/ft ≥ DN75)",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "IPC 2021 Table 704.1 mandates 2% (1/4 in/ft) for ≤ 2-1/2 in pipes "
                    "and 1% (1/8 in/ft) for 3–6 in drains; verify laid slopes on plan."
                ),
            ),
            StandardValue(
                4.9,
                unit="m",
                citation=f"{self._DOC} Table 909.1 — trap-arm maximum developed length (16 ft / 4.9 m for 4 in)",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "IPC 2021 Table 909.1 limits unvented trap-arm length by pipe diameter "
                    "(1-1/4 in: 5 ft, 1-1/2 in: 6 ft, 2 in: 8 ft, 3 in: 12 ft, 4 in: 16 ft)."
                ),
            ),
        ]
        return [v for v in candidates if v.is_unverified]


# ── ASHRAE 62.1 / IMC 2021 Ventilation Profile ───────────────────────────────

_ASHRAE_ACH_VALUES: dict[RoomType, float] = {
    RoomType.corridor: 2.0,
    RoomType.lobby: 3.0,
    RoomType.office: 4.0,
    RoomType.bedroom: 3.0,
    RoomType.livingRoom: 4.0,
    RoomType.classroom: 6.0,
    RoomType.meetingRoom: 6.0,
    RoomType.retail: 5.0,
    RoomType.restaurant: 8.0,
    RoomType.toilet: 12.0,
    RoomType.hospitalWard: 6.0,
    RoomType.laboratory: 8.0,
    RoomType.serverRoom: 15.0,
    RoomType.commercialKitchen: 20.0,
}

_ASHRAE_COOLING_DENSITY_BTU_M2: dict[RoomType, float] = {
    RoomType.corridor: 350.0,
    RoomType.lobby: 450.0,
    RoomType.office: 450.0,
    RoomType.bedroom: 400.0,
    RoomType.livingRoom: 450.0,
    RoomType.classroom: 550.0,
    RoomType.meetingRoom: 650.0,
    RoomType.retail: 550.0,
    RoomType.restaurant: 700.0,
    RoomType.toilet: 400.0,
    RoomType.hospitalWard: 500.0,
    RoomType.laboratory: 750.0,
    RoomType.serverRoom: 1200.0,
    RoomType.commercialKitchen: 1000.0,
}


@dataclass(frozen=True, slots=True)
class Ashrae62VentilationProfile(VentilationStandardsProfile):
    """US ASHRAE Standard 62.1-2022 / IMC 2021 ventilation & HVAC profile."""

    _DOC = "ASHRAE 62.1-2022 / IMC 2021"

    @property
    def name(self) -> str:
        return "ASHRAE 62.1 / IMC 2021 (US Ventilation & IAQ)"

    @property
    def revision(self) -> str:
        return (
            "ASHRAE Standard 62.1-2022 Table 6-1 / IMC 2021 Table 403.3.1.1 "
            "(normalized ACH + ASHRAE Fundamentals cooling density)"
        )

    def recommended_ach(self, type: RoomType) -> StandardValue[float]:  # noqa: A002
        rt = RoomType(type)
        ach = _ASHRAE_ACH_VALUES[rt]
        label = room_type_label(rt)
        return StandardValue(
            ach,
            unit="ACH (1/h)",
            citation=(
                f"{self._DOC} — design air-change rate ({label})"
            ),
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                f"{label}: {ach:.1f} ACH design circulation / exhaust target derived from "
                "ASHRAE 62.1-2022 Table 6-1 (Vbz = Rp·Pz + Ra·Az) and IMC 2021 "
                "Table 403.3.1.1 exhaust rates at nominal 3.0 m ceiling height. "
                "Confirm against space occupancy density Pz."
            ),
        )

    def cooling_load_density_btu_per_hr_m2(self, type: RoomType) -> StandardValue[float]:  # noqa: A002
        rt = RoomType(type)
        d = _ASHRAE_COOLING_DENSITY_BTU_M2[rt]
        label = room_type_label(rt)
        return StandardValue(
            d,
            unit="BTU/h per m2",
            citation=(
                f"ASHRAE Fundamentals / ASHRAE 90.1 — cooling load density estimate ({label})"
            ),
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                f"{label}: {d:.0f} BTU/h per m² floor (ASHRAE 90.1-compliant envelope "
                "preliminary estimate). Confirm with detailed RTS / Heat Balance load calculation."
            ),
        )

    def grille_application_for(self, type: RoomType) -> GrilleApplication:  # noqa: A002
        return SniVentilationProfile().grille_application_for(type)

    @property
    def verify_checklist(self) -> list[StandardValue[Any]]:
        return [
            StandardValue(
                "ASHRAE 62.1-2022 Table 6-1 outdoor-air & total ACH equivalence",
                unit="ACH (1/h)",
                citation=f"{self._DOC} Table 6-1 / Table 403.3.1.1 — ACH ventilation rates",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "ASHRAE 62.1 defines minimum breathing-zone outdoor airflow as "
                    "Vbz = Rp·Pz + Ra·Az (cfm/person + cfm/ft²); the room ACH values "
                    "are normalized design targets requiring verification against actual "
                    "occupancy Pz and AHU outdoor-air fraction."
                ),
            ),
            StandardValue(
                "ASHRAE Fundamentals / 90.1 preliminary cooling-load area density",
                unit="BTU/h per m2",
                citation="ASHRAE Handbook — Fundamentals — area cooling-load allowance",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "Simple-mode BTU/h per m² cooling allowances reflect ASHRAE 90.1 "
                    "envelope baselines; run detailed cooling-load calculation with "
                    "project solar/glazing and internal gain schedules for final sizing."
                ),
            ),
            StandardValue(
                "ASHRAE 62.1 / IMC §501.3 extract-only exhaust path (restrooms & kitchens)",
                unit="rule",
                citation=f"{self._DOC} Class 2/3/4 air — no recirculation from toilet/kitchen spaces",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "Restroom and commercial-kitchen exhaust (IMC Table 403.3.1.1 / "
                    "ASHRAE 62.1 §5.16) must discharge directly outdoors with zero recirculation."
                ),
            ),
        ]


# ── NEC / NFPA 70 Electrical Profile ─────────────────────────────────────────

# NEC Table 310.16 metric-mapped ampacity tables (A) for Cu at 60 °C (PVC/TW)
# and 75 °C (XLPE/THHN/XHHW terminations per NEC §110.14(C)).
_NEC_CU_60C_CONDUIT: dict[float, float] = {
    1.5: 15.0, 2.5: 15.0, 4.0: 20.0, 6.0: 30.0, 10.0: 40.0, 16.0: 55.0,
    25.0: 70.0, 35.0: 95.0, 50.0: 125.0, 70.0: 145.0, 95.0: 165.0,
    120.0: 195.0, 150.0: 240.0, 185.0: 260.0, 240.0: 320.0, 300.0: 350.0,
}

_NEC_CU_75C_CONDUIT: dict[float, float] = {
    1.5: 18.0, 2.5: 20.0, 4.0: 25.0, 6.0: 35.0, 10.0: 50.0, 16.0: 65.0,
    25.0: 85.0, 35.0: 115.0, 50.0: 150.0, 70.0: 175.0, 95.0: 200.0,
    120.0: 230.0, 150.0: 285.0, 185.0: 310.0, 240.0: 380.0, 300.0: 420.0,
}

_NEC_AMBIENT_60C: dict[float, float] = {
    10.0: 1.29, 15.0: 1.22, 20.0: 1.15, 25.0: 1.08, 30.0: 1.00,
    35.0: 0.91, 40.0: 0.82, 45.0: 0.71, 50.0: 0.58, 55.0: 0.41, 60.0: 0.25,
}

_NEC_AMBIENT_75C: dict[float, float] = {
    10.0: 1.20, 15.0: 1.15, 20.0: 1.11, 25.0: 1.05, 30.0: 1.00,
    35.0: 0.94, 40.0: 0.88, 45.0: 0.82, 50.0: 0.75, 55.0: 0.67, 60.0: 0.58,
}

# NEC Table 310.15(C)(1) current-carrying conductors adjustment (per 3-phase circuit count)
_NEC_GROUPING_FACTORS: dict[float, float] = {
    1.0: 1.00, 2.0: 0.80, 3.0: 0.70, 4.0: 0.50, 5.0: 0.50, 6.0: 0.50,
    7.0: 0.45, 8.0: 0.45, 9.0: 0.45, 12.0: 0.40, 16.0: 0.35, 20.0: 0.35,
}

_NEC_COPPER_BUSBAR: tuple[CopperBarSize, ...] = PuilProfile().copper_busbar_table


@dataclass(frozen=True, slots=True)
class NecElectricalProfile(ElectricalStandardsProfile):
    """US NFPA 70 (NEC 2023) electrical standards profile."""

    _DOC = "NFPA 70 (NEC 2023)"
    _AL_AMPACITY_RATIO = 0.78
    _AL_RESISTANCE_RATIO = 1.61

    @property
    def name(self) -> str:
        return "NEC / NFPA 70 — National Electrical Code (US)"

    @property
    def revision(self) -> str:
        return (
            "NFPA 70 (NEC 2023) — 3% branch / 5% total feeder+branch voltage drop, "
            "Table 310.16 ampacity, §240.6(A) OCPD & Art. 250 grounding"
        )

    # ── Supply / voltages ─────────────────────────────────────────────────

    @property
    def nominal_line_voltage(self) -> StandardValue[Voltage]:
        return StandardValue(
            Voltage(480.0),
            unit="V",
            citation=f"{self._DOC} / ANSI C84.1 — nominal 3-phase commercial LV line voltage (480Y/277 V)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "US commercial 3-phase nominal 480Y/277 V (or 208Y/120 V for light "
                "commercial); panel-level declared voltage governs circuit calculation."
            ),
        )

    @property
    def nominal_single_phase_voltage(self) -> StandardValue[Voltage]:
        return StandardValue(
            Voltage(120.0),
            unit="V",
            citation=f"{self._DOC} / ANSI C84.1 — nominal US single-phase branch voltage (120 V)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note="US single-phase L-N nominal 120 V (120/240 V split-phase or 208Y/120 V).",
        )

    @property
    def nominal_phase_voltage(self) -> StandardValue[Voltage]:
        return StandardValue(
            Voltage(277.0),
            unit="V",
            citation=f"{self._DOC} / ANSI C84.1 — nominal 480Y/277 V phase-to-neutral U0 (277 V)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note="277 V line-to-neutral on 480Y/277 V commercial systems (120 V on 208Y/120 V).",
        )

    @property
    def nominal_frequency_hz(self) -> StandardValue[float]:
        return StandardValue(
            60.0,
            unit="Hz",
            citation="ANSI C84.1 / NFPA 70 (NEC 2023) — nominal US grid frequency (60 Hz)",
            verified=True,
            status=VerificationStatus.sniVerbatim,
            note="North American nominal supply frequency 60 Hz.",
        )

    # ── Voltage drop ──────────────────────────────────────────────────────

    @property
    def max_voltage_drop_general(self) -> StandardValue[float]:
        return StandardValue(
            0.05,
            unit="%",
            citation=f"{self._DOC} §210.19(A) Info Note 3 & §215.2(A)(1) Info Note 2 — max combined feeder + branch voltage drop (5%)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "NEC Informational Notes recommend maximum 3% voltage drop on any "
                "feeder or branch circuit individually and 5% combined total from "
                "service entrance to the furthest outlet."
            ),
        )

    @property
    def max_voltage_drop_lighting(self) -> StandardValue[float]:
        return StandardValue(
            0.03,
            unit="%",
            citation=f"{self._DOC} §210.19(A) Info Note 3 — max branch-circuit voltage drop (3%)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note="NEC §210.19(A) Informational Note No. 3: max 3% voltage drop on branch circuits.",
        )

    @property
    def max_voltage_drop_branch(self) -> StandardValue[float]:
        """NEC 3% single branch-circuit voltage drop limit (applies to all branch circuits)."""
        return StandardValue(
            0.03,
            unit="%",
            citation=f"{self._DOC} §210.19(A) Info Note 3 — max single branch-circuit voltage drop (3%)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "NEC §210.19(A) recommends ≤ 3% voltage drop on individual branch "
                "circuits (both lighting and power/receptacle) and ≤ 5% total feeder + branch."
            ),
        )

    @property
    def maxVoltageDropBranch(self) -> StandardValue[float]:
        return self.max_voltage_drop_branch

    # ── Cable sizing constants ────────────────────────────────────────────

    @property
    def continuous_load_factor(self) -> StandardValue[float]:
        return StandardValue(
            1.25,
            unit="×",
            citation=f"{self._DOC} §210.19(A)(1), §215.2(A)(1), §430.22 — 125% continuous load & motor branch factor",
            verified=True,
            status=VerificationStatus.sniVerbatim,
            note=(
                "NEC §210.19(A)(1) and §215.2(A)(1) require conductor ampacity ≥ 125% "
                "of continuous load; NEC §430.22 requires ≥ 125% of motor FLC."
            ),
        )

    @property
    def standard_sections_mm2(self) -> list[float]:
        return [
            1.5, 2.5, 4.0, 6.0, 10.0, 16.0, 25.0, 35.0,
            50.0, 70.0, 95.0, 120.0, 150.0, 185.0, 240.0, 300.0,
        ]

    @property
    def aluminium_min_section_mm2(self) -> float:
        return 16.0

    def min_section_mm2(
        self,
        *,
        lighting: bool,
        trunk: bool,
        three_phase: bool = False,
        threePhase: bool | None = None,
    ) -> float:
        tp = threePhase if threePhase is not None else three_phase
        if trunk:
            return 4.0 if tp else 4.0
        return 2.5 if lighting else 4.0  # #14 AWG (~2.5 mm2) lighting / #12 AWG (~4.0 mm2) power

    # ── Ampacity (NEC Table 310.16) ───────────────────────────────────────

    def ref_method_for(self, method: CableInstallMethod) -> RefMethod:
        return PuilProfile().ref_method_for(method)

    def ampacity(
        self,
        section_mm2: float,
        *,
        insulation: ConductorInsulation = ConductorInsulation.pvc,
        material: ConductorMaterial = ConductorMaterial.copper,
        method: CableInstallMethod = CableInstallMethod.conduit,
    ) -> Current:
        ins = ConductorInsulation(insulation)
        mat = ConductorMaterial(material)
        m = CableInstallMethod(method)
        key = float(section_mm2)
        base = (_NEC_CU_75C_CONDUIT if ins is ConductorInsulation.xlpe else _NEC_CU_60C_CONDUIT).get(key, 0.0)
        if base <= 0.0:
            return Current(0.0)
        # NEC Table 310.16 raceway vs free-air (Table 310.17) / direct burial adjustment
        if m is CableInstallMethod.wall:
            mult = 1.06
        elif m in (CableInstallMethod.air, CableInstallMethod.tray):
            mult = 1.15
        elif m is CableInstallMethod.buried:
            mult = 0.90
        else:
            mult = 1.00
        cu = round(base * mult, 1)
        a = cu * self._AL_AMPACITY_RATIO if mat is ConductorMaterial.aluminum else cu
        return Current(a)

    def conductor_resistance_ohm_per_km(
        self,
        section_mm2: float,
        *,
        material: ConductorMaterial = ConductorMaterial.copper,
    ) -> float:
        return PuilProfile().conductor_resistance_ohm_per_km(section_mm2, material=material)

    @property
    def conductor_reactance_ohm_per_km(self) -> float:
        return 0.11  # NEC Ch. 9 Table 9 representative 60 Hz reactance in conduit (ohm/km)

    # ── Derating (NEC Table 310.15) ───────────────────────────────────────

    def ambient_temp_factors(self, insulation: ConductorInsulation) -> dict[float, float]:
        return dict(_NEC_AMBIENT_75C if ConductorInsulation(insulation) is ConductorInsulation.xlpe else _NEC_AMBIENT_60C)

    @property
    def grouping_factors(self) -> dict[float, float]:
        return dict(_NEC_GROUPING_FACTORS)

    @property
    def soil_thermal_resistivity_factors(self) -> dict[float, float]:
        return PuilProfile().soil_thermal_resistivity_factors

    @property
    def soil_thermal_resistivity_reference_km_w(self) -> float:
        return 0.9  # NEC Annex B / Table 310.15 rho=90 C*cm/W (0.9 K*m/W)

    def ground_temp_factors(self, insulation: ConductorInsulation) -> dict[float, float]:
        return PuilProfile().ground_temp_factors(insulation)

    @property
    def depth_of_laying_factors(self) -> dict[float, float]:
        return PuilProfile().depth_of_laying_factors

    # ── Protection (NEC §240.6(A) standard ampere ratings) ────────────────

    @property
    def mcb_ratings_a(self) -> list[float]:
        return [15.0, 20.0, 25.0, 30.0, 35.0, 40.0, 45.0, 50.0, 60.0]

    @property
    def mccb_ratings_a(self) -> list[float]:
        return [
            70.0, 80.0, 90.0, 100.0, 110.0, 125.0, 150.0, 175.0,
            200.0, 225.0, 250.0, 300.0, 350.0, 400.0, 450.0, 500.0,
            600.0, 700.0, 800.0, 1000.0, 1200.0, 1600.0,
        ]

    @property
    def acb_ratings_a(self) -> list[float]:
        return [2000.0, 2500.0, 3000.0, 4000.0]

    @property
    def standard_breaker_ratings_a(self) -> list[float]:
        return [*self.mcb_ratings_a, *self.mccb_ratings_a, *self.acb_ratings_a]

    def breaker_class_for(self, rating_a: float) -> BreakerClass:
        if rating_a <= 60.0:
            return BreakerClass.mcb
        if rating_a <= 1600.0:
            return BreakerClass.mccb
        return BreakerClass.acb

    def recommended_curve(self, *, lighting: bool, motor: bool) -> BreakerCurve:
        if lighting:
            return BreakerCurve.b
        if motor:
            return BreakerCurve.d
        return BreakerCurve.c

    # ── Grounding & Bonding (NEC Art. 250) ────────────────────────────────

    def pe_conductor_size_mm2(self, phase_csa_mm2: float) -> float:
        """NEC Table 250.122 Equipment Grounding Conductor (metric equivalent)."""
        csa = float(phase_csa_mm2)
        if csa <= 16.0:
            return max(2.5, csa if csa <= 6.0 else 10.0)
        if csa <= 35.0:
            return 16.0
        if csa <= 70.0:
            return 25.0
        if csa <= 120.0:
            return 35.0
        if csa <= 240.0:
            return 50.0
        return 70.0

    def neutral_conductor_size_mm2(
        self,
        phase_csa_mm2: float,
        *,
        reduced: bool = False,
    ) -> float:
        return PuilProfile().neutral_conductor_size_mm2(phase_csa_mm2, reduced=reduced)

    def main_earthing_conductor_mm2(self, supply_pe_mm2: float) -> float:
        """NEC Table 250.66 Grounding Electrode Conductor (GEC) metric equivalent."""
        pe = float(supply_pe_mm2)
        lower = pe if pe > 16.0 else 16.0
        return lower if lower < 70.0 else 70.0

    def main_bonding_conductor_mm2(self, supply_pe_mm2: float) -> float:
        """NEC §250.102(C)(1) Supply-side bonding jumper metric equivalent."""
        return PuilProfile().main_bonding_conductor_mm2(supply_pe_mm2)

    @property
    def max_earth_resistance(self) -> StandardValue[Resistance]:
        return StandardValue(
            Resistance(25.0),
            unit="Ω",
            citation=f"{self._DOC} §250.53(A)(2) — single ground electrode resistance (≤ 25 Ω)",
            verified=False,
            status=VerificationStatus.secondarySource,
            note=(
                "NEC §250.53(A)(2) permits a single rod/pipe/plate electrode ≤ 25 Ω "
                "(otherwise supplemented by a second electrode); commercial facilities "
                "commonly target ≤ 5 Ω."
            ),
        )

    # ── Busbar (UL 891 / NEC Art. 408) ────────────────────────────────────

    @property
    def copper_busbar_table(self) -> list[CopperBarSize]:
        return list(_NEC_COPPER_BUSBAR)

    @property
    def copper_current_density_a_per_mm2(self) -> float:
        return 1.55  # 1000 A/in2 UL 891 / NEMA PB 2 copper busbar benchmark

    @property
    def max_ways_per_busbar(self) -> int:
        return 12

    @property
    def max_busbar_section_current_a(self) -> Current:
        return _NEC_COPPER_BUSBAR[-1].ampacity_a

    @property
    def busbar_short_time_density_a_per_mm2(self) -> float:
        return 80.0

    def busbar_peak_factor(self, fault_ka: float) -> float:
        return PuilProfile().busbar_peak_factor(fault_ka)

    # ── Verify checklist ──────────────────────────────────────────────────

    @property
    def verify_checklist(self) -> list[StandardValue[Any]]:
        candidates: list[StandardValue[Any]] = [
            self.nominal_line_voltage,
            self.nominal_single_phase_voltage,
            self.nominal_phase_voltage,
            self.max_voltage_drop_general,
            self.max_voltage_drop_lighting,
            self.max_voltage_drop_branch,
            self.max_earth_resistance,
            StandardValue(
                "NEC Table 310.16 ampacity (60 °C / 75 °C Cu & Al) mapped to IEC mm² ladder",
                unit="table",
                citation=f"{self._DOC} Table 310.16 & §110.14(C) — metric-mapped conductor ampacities",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "Table 310.16 AWG/kcmil ampacities are mapped to the closest metric "
                    "mm² cross-sections (75 °C terminal rating for feeders/equipment, "
                    "60 °C for PVC/TW). Confirm exact AWG/kcmil wire gauge schedule on SLD."
                ),
            ),
            StandardValue(
                "NEC Table 250.122 EGC & Table 250.66 GEC metric-equivalent grounding sizes",
                unit="table",
                citation=f"{self._DOC} Table 250.122 & Table 250.66 — grounding conductor sizing",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "Equipment grounding and grounding electrode conductors are mapped "
                    "from NEC Art. 250 AWG tables to the metric mm² ladder; verify "
                    "parallel-raceway EGC sizing against §250.122(F)."
                ),
            ),
            StandardValue(
                "NEC §240.6(A) standard ampere ratings (15–4000 A) & UL 891 copper busbar",
                unit="A",
                citation=f"{self._DOC} §240.6(A) & UL 891 — standard OCPD & switchboard busbars",
                verified=False,
                status=VerificationStatus.secondarySource,
                note=(
                    "Breaker frame steps follow NEC §240.6(A) standard ratings; verify "
                    "AIC/SCCR series ratings and UL 489 / UL 891 manufacturer listings."
                ),
            ),
        ]
        return [v for v in candidates if v.is_unverified]


# ── Standards Bundle Registry & Selector ─────────────────────────────────────


@dataclass(frozen=True, slots=True)
class StandardsBundle:
    """Coordinated set of plumbing, ventilation, and electrical standards profiles."""

    profile_id: str
    label: str
    plumbing: StandardsProfile
    ventilation: VentilationStandardsProfile
    electrical: ElectricalStandardsProfile

    @property
    def profileId(self) -> str:
        return self.profile_id

    @property
    def verify_checklist(self) -> list[StandardValue[Any]]:
        return [
            *self.plumbing.verify_checklist,
            *self.ventilation.verify_checklist,
            *self.electrical.verify_checklist,
        ]

    @property
    def verifyChecklist(self) -> list[StandardValue[Any]]:
        return self.verify_checklist


STANDARDS_PROFILES: dict[str, StandardsBundle] = {
    "sni_puil": StandardsBundle(
        profile_id="sni_puil",
        label="Indonesian SNI / PUIL (SNI 8153 / SNI 03-6572 / PUIL 2011)",
        plumbing=SniProfile(),
        ventilation=SniVentilationProfile(),
        electrical=PuilProfile(),
    ),
    "us_ipc_nec": StandardsBundle(
        profile_id="us_ipc_nec",
        label="US / International (IPC 2021 / ASHRAE 62.1 / NEC NFPA 70)",
        plumbing=IpcWaterDrainageProfile(),
        ventilation=Ashrae62VentilationProfile(),
        electrical=NecElectricalProfile(),
    ),
}


def get_standards_bundle(profile_id: str | None = "sni_puil") -> StandardsBundle:
    """Return the StandardsBundle for ``profile_id`` (defaults to ``"sni_puil"``).

    Raises ``ValueError`` for an unrecognized profile identifier.
    """
    key = "sni_puil" if (profile_id is None or profile_id == "") else str(profile_id)
    bundle = STANDARDS_PROFILES.get(key)
    if bundle is None:
        valid = ", ".join(sorted(STANDARDS_PROFILES.keys()))
        raise ValueError(f"Unknown standards_profile {profile_id!r}; expected one of: {valid}")
    return bundle
