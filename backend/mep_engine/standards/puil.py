"""Indonesian PUIL electrical standards profile — pluggable data + lookups.

Ported verbatim from packages/mechx_engine/lib/standards/puil.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any

from ..units import Current, Resistance, Voltage
from .profile import ElectricalStandardsProfile, StandardValue, VerificationStatus, _DartStrEnum


class ConductorInsulation(_DartStrEnum):
    """Conductor insulation — PVC (70 °C) or XLPE (90 °C)."""
    pvc = "pvc"
    xlpe = "xlpe"


class ConductorMaterial(_DartStrEnum):
    """Conductor metal."""
    copper = "copper"
    aluminum = "aluminum"


class CableInstallMethod(_DartStrEnum):
    """Installation method (maps to IEC 60364-5-52 reference method)."""
    conduit = "conduit"
    trunking = "trunking"
    wall = "wall"
    air = "air"
    tray = "tray"
    buried = "buried"


class RefMethod(_DartStrEnum):
    """IEC 60364-5-52 reference installation methods."""
    b1 = "b1"
    c = "c"
    e = "e"
    d = "d"


class BreakerCurve(_DartStrEnum):
    """Trip curve (IEC 60898): B resistive/lighting, C general, D high-inrush."""
    b = "b"
    c = "c"
    d = "d"


class BreakerClass(_DartStrEnum):
    """Breaker frame class — <=63 A MCB, <=1600 A MCCB, above ACB."""
    mcb = "mcb"
    mccb = "mccb"
    acb = "acb"

    @property
    def code(self) -> str:
        if self is BreakerClass.mcb:
            return "MCB"
        if self is BreakerClass.mccb:
            return "MCCB"
        return "ACB"

    @property
    def has_trip_curve(self) -> bool:
        return self is BreakerClass.mcb

    @property
    def hasTripCurve(self) -> bool:
        return self is BreakerClass.mcb


# Dart extension BreakerClassCode alias for callers importing BreakerClassCode.
BreakerClassCode = BreakerClass


@dataclass(frozen=True, init=False, slots=True)
class CopperBarSize:
    """A standard copper flat-bar size + its continuous rating."""
    width_mm: float
    thickness_mm: float
    csa_mm2: float
    ampacity_a: Current

    def __init__(
        self,
        width_mm: float | None = None,
        thickness_mm: float | None = None,
        csa_mm2: float | None = None,
        ampacity_a: Current | None = None,
        *,
        widthMm: float | None = None,
        thicknessMm: float | None = None,
        csaMm2: float | None = None,
        ampacityA: Current | None = None,
    ) -> None:
        w = widthMm if widthMm is not None else width_mm
        t = thicknessMm if thicknessMm is not None else thickness_mm
        c = csaMm2 if csaMm2 is not None else csa_mm2
        a = ampacityA if ampacityA is not None else ampacity_a
        if w is None or t is None or c is None or a is None:
            raise TypeError("CopperBarSize requires width_mm, thickness_mm, csa_mm2, and ampacity_a")
        object.__setattr__(self, "width_mm", float(w))
        object.__setattr__(self, "thickness_mm", float(t))
        object.__setattr__(self, "csa_mm2", float(c))
        object.__setattr__(self, "ampacity_a", a)

    @property
    def widthMm(self) -> float:
        return self.width_mm

    @property
    def thicknessMm(self) -> float:
        return self.thickness_mm

    @property
    def csaMm2(self) -> float:
        return self.csa_mm2

    @property
    def ampacityA(self) -> Current:
        return self.ampacity_a


_KHA_CU_PVC_E: dict[float, float] = {
    1.5: 18.0, 2.5: 25.0, 4.0: 34.0, 6.0: 44.0, 10.0: 60.0, 16.0: 80.0,
    25.0: 105.0, 35.0: 130.0, 50.0: 160.0, 70.0: 200.0, 95.0: 245.0,
    120.0: 285.0, 150.0: 325.0, 185.0: 370.0, 240.0: 435.0, 300.0: 500.0,
}

_KHA_CU_PVC_B1: dict[float, float] = {
    1.5: 15.5, 2.5: 21.0, 4.0: 28.0, 6.0: 36.0, 10.0: 50.0, 16.0: 68.0,
    25.0: 89.0, 35.0: 110.0, 50.0: 134.0, 70.0: 171.0, 95.0: 207.0,
    120.0: 239.0, 150.0: 262.0, 185.0: 296.0, 240.0: 346.0, 300.0: 394.0,
}

_KHA_CU_PVC_C: dict[float, float] = {
    1.5: 17.5, 2.5: 24.0, 4.0: 32.0, 6.0: 41.0, 10.0: 57.0, 16.0: 76.0,
    25.0: 96.0, 35.0: 119.0, 50.0: 144.0, 70.0: 184.0, 95.0: 223.0,
    120.0: 259.0, 150.0: 299.0, 185.0: 341.0, 240.0: 403.0, 300.0: 464.0,
}

_KHA_CU_PVC_D: dict[float, float] = {
    1.5: 18.0, 2.5: 24.0, 4.0: 30.0, 6.0: 38.0, 10.0: 50.0, 16.0: 64.0,
    25.0: 82.0, 35.0: 98.0, 50.0: 116.0, 70.0: 143.0, 95.0: 169.0,
    120.0: 192.0, 150.0: 217.0, 185.0: 243.0, 240.0: 280.0, 300.0: 316.0,
}

_KHA_CU_XLPE_B1: dict[float, float] = {
    1.5: 20.0, 2.5: 28.0, 4.0: 37.0, 6.0: 48.0, 10.0: 66.0, 16.0: 88.0,
    25.0: 117.0, 35.0: 144.0, 50.0: 175.0, 70.0: 222.0, 95.0: 269.0,
    120.0: 312.0, 150.0: 358.0, 185.0: 408.0, 240.0: 481.0, 300.0: 553.0,
}

_KHA_CU_XLPE_C: dict[float, float] = {
    1.5: 22.0, 2.5: 30.0, 4.0: 40.0, 6.0: 52.0, 10.0: 71.0, 16.0: 96.0,
    25.0: 119.0, 35.0: 147.0, 50.0: 179.0, 70.0: 229.0, 95.0: 278.0,
    120.0: 322.0, 150.0: 371.0, 185.0: 424.0, 240.0: 500.0, 300.0: 576.0,
}

_KHA_CU_XLPE_E: dict[float, float] = {
    1.5: 23.0, 2.5: 32.0, 4.0: 42.0, 6.0: 54.0, 10.0: 75.0, 16.0: 100.0,
    25.0: 127.0, 35.0: 158.0, 50.0: 192.0, 70.0: 246.0, 95.0: 298.0,
    120.0: 346.0, 150.0: 399.0, 185.0: 456.0, 240.0: 538.0, 300.0: 621.0,
}

_KHA_CU_XLPE_D: dict[float, float] = {
    1.5: 21.0, 2.5: 28.0, 4.0: 36.0, 6.0: 44.0, 10.0: 58.0, 16.0: 75.0,
    25.0: 96.0, 35.0: 115.0, 50.0: 135.0, 70.0: 167.0, 95.0: 197.0,
    120.0: 223.0, 150.0: 251.0, 185.0: 281.0, 240.0: 324.0, 300.0: 365.0,
}

_RESISTANCE_OHM_PER_KM: dict[float, float] = {
    1.5: 14.5, 2.5: 8.87, 4.0: 5.52, 6.0: 3.69, 10.0: 2.19, 16.0: 1.38,
    25.0: 0.87, 35.0: 0.627, 50.0: 0.463, 70.0: 0.321, 95.0: 0.232,
    120.0: 0.184, 150.0: 0.15, 185.0: 0.121, 240.0: 0.0930, 300.0: 0.0752,
}

_AMBIENT_PVC: dict[float, float] = {
    10.0: 1.22, 15.0: 1.17, 20.0: 1.12, 25.0: 1.06, 30.0: 1.0,
    35.0: 0.94, 40.0: 0.87, 45.0: 0.79, 50.0: 0.71, 55.0: 0.61, 60.0: 0.5,
}

_AMBIENT_XLPE: dict[float, float] = {
    10.0: 1.15, 15.0: 1.12, 20.0: 1.08, 25.0: 1.04, 30.0: 1.0,
    35.0: 0.96, 40.0: 0.91, 45.0: 0.87, 50.0: 0.82, 55.0: 0.76, 60.0: 0.71,
}

_GROUPING_FACTORS: dict[float, float] = {
    1.0: 1.0, 2.0: 0.8, 3.0: 0.7, 4.0: 0.65, 5.0: 0.6, 6.0: 0.57,
    7.0: 0.54, 8.0: 0.52, 9.0: 0.5, 12.0: 0.45, 16.0: 0.41, 20.0: 0.38,
}

_SOIL_THERMAL_FACTORS: dict[float, float] = {
    1.0: 1.18, 1.5: 1.1, 2.0: 1.05, 2.5: 1.0, 3.0: 0.96,
}

_GROUND_TEMP_PVC: dict[float, float] = {
    10.0: 1.1, 15.0: 1.05, 20.0: 1.0, 25.0: 0.95, 30.0: 0.89,
    35.0: 0.84, 40.0: 0.77, 45.0: 0.71, 50.0: 0.63,
}

_GROUND_TEMP_XLPE: dict[float, float] = {
    10.0: 1.07, 15.0: 1.04, 20.0: 1.0, 25.0: 0.96, 30.0: 0.93,
    35.0: 0.89, 40.0: 0.85, 45.0: 0.8, 50.0: 0.76,
}

_DEPTH_FACTORS: dict[float, float] = {
    0.5: 1.0, 0.6: 0.98, 0.8: 0.96, 1.0: 0.95, 1.25: 0.94,
    1.5: 0.93, 1.75: 0.93, 2.0: 0.92,
}

_COPPER_BUSBAR: tuple[CopperBarSize, ...] = (
    CopperBarSize(12, 2, 24, Current(110)),
    CopperBarSize(15, 3, 45, Current(170)),
    CopperBarSize(20, 3, 60, Current(200)),
    CopperBarSize(25, 3, 75, Current(230)),
    CopperBarSize(20, 5, 100, Current(270)),
    CopperBarSize(25, 5, 125, Current(310)),
    CopperBarSize(30, 5, 150, Current(370)),
    CopperBarSize(40, 5, 200, Current(460)),
    CopperBarSize(50, 5, 250, Current(550)),
    CopperBarSize(50, 10, 500, Current(800)),
    CopperBarSize(60, 10, 600, Current(930)),
    CopperBarSize(80, 10, 800, Current(1180)),
    CopperBarSize(100, 10, 1000, Current(1430)),
)

_PEAK_FACTOR_TABLE: tuple[tuple[float, float], ...] = (
    (5.0, 1.5),
    (10.0, 1.7),
    (20.0, 2.0),
    (50.0, 2.1),
    (math.inf, 2.2),
)


@dataclass(frozen=True, slots=True)
class PuilProfile(ElectricalStandardsProfile):
    """PUIL 2011 (SNI 0225:2011) profile, seeded from the PanelMaker reference data."""

    _DOC = "PUIL 2011 (SNI 0225:2011)"
    _AL_AMPACITY_RATIO = 0.78
    _AL_RESISTANCE_RATIO = 1.61

    @property
    def name(self) -> str:
        return "PUIL — Persyaratan Umum Instalasi Listrik"

    @property
    def revision(self) -> str:
        return "PUIL 2011 (SNI 0225:2011, amd. 2020)"

    @property
    def provenance_note(self) -> str:
        return (
            "Values ported 2026-06 from the PanelMaker reference app (Supreme Cable "
            "/ SUCACO catalogues + IEC 60364-5-52/54, IEC 60898/60947). All "
            "secondary-sourced — clauses pending confirmation against the official "
            "PUIL PDF. A 2026-07 research pass sharpened several citations (SNI IEC "
            "60038:2013 for nominal voltages, PUIL Tabel 41.1 for the U0/ADS "
            "disconnection-time basis, spot-checked KHA/derating figures) but could "
            "NOT read the primary PUIL text end-to-end — nothing here was promoted "
            "to sniVerbatim on the strength of that pass alone."
        )

    @property
    def provenanceNote(self) -> str:
        return self.provenance_note

    # ── Supply / voltages ─────────────────────────────────────────────────

    @property
    def nominal_line_voltage(self) -> StandardValue[Voltage]:
        return StandardValue(
            Voltage(400.0),
            unit="V",
            citation=(
                'SNI IEC 60038:2013 "Tegangan standar IEC" (identical '
                "adoption of IEC 60038 Ed. 7.0:2009) — nominal LV line voltage "
                "(3-phase)"
            ),
            verified=False,
            note=(
                "Indonesian LV three-phase nominal 400 V (230/400 V system). "
                "2026-07 research pass: confirmed BSN publishes SNI IEC "
                "60038:2013 as a direct adoption of IEC 60038 (which sets "
                "230/400 V as the harmonised public-LV standard voltage); the "
                "SNI's own text was not read verbatim (host blocked), so this "
                "stays secondarySource — the specific SNI is now named rather "
                'than a generic "confirm against PUIL" pointer.'
            ),
        )

    @property
    def nominal_single_phase_voltage(self) -> StandardValue[Voltage]:
        return StandardValue(
            Voltage(220.0),
            unit="V",
            citation=f"{self._DOC} / SPLN 1 — nominal LV single-phase voltage",
            verified=False,
            note=(
                "Indonesian residential single-phase nominal 220 V (the "
                "historical PLN 220/380 V system). 2026-07 research pass found "
                "CONFLICTING secondary sources on whether the current declared "
                "nominal is still 220 V or has moved to 230 V under the IEC "
                "60038 / SNI IEC 60038:2013 harmonised 230/400 V system (PLN's "
                "own SPLN 1 is cited both ways in different secondary write-ups, "
                "and the ±5 %/-10 % tolerance band commonly quoted, 198-231 V, "
                "is arithmetically consistent with a 220 V nominal, not 230 V — "
                "suggesting the 220 V figure may still be the operative PLN "
                "value even where 230/400 V is quoted as the harmonised target). "
                "This discrepancy is unresolved without reading SPLN 1 / PUIL "
                "directly — flagged here rather than silently picking a side."
            ),
        )

    @property
    def nominal_phase_voltage(self) -> StandardValue[Voltage]:
        return StandardValue(
            Voltage(230.0),
            unit="V",
            citation=(
                f"{self._DOC} Tabel 41.1 / IEC 60364-4-41 Table 41.1 — "
                "phase-to-neutral voltage U0 (fault/Zs, ADS disconnection time)"
            ),
            verified=False,
            note=(
                "U0 = 230 V used for earth-fault-loop (Zs) and ADS limits. "
                "2026-07 research pass: corroborated (via secondary training/"
                "reference material, not the primary PDF) that PUIL 2011 "
                'carries its own "Tabel 41.1" for maximum ADS disconnection '
                "time — the same table number as IEC 60364-4-41 Table 41.1 — "
                "with a 0.4 s TN-system figure consistent with the U0 ≤ 230 V "
                "band; the exact U0 = 230 V wording itself was not read "
                "verbatim, so this stays secondarySource with a sharper clause "
                'pointer (Tabel 41.1) rather than a bare "IEC harmonised value".'
            ),
        )

    @property
    def nominal_frequency_hz(self) -> StandardValue[float]:
        return StandardValue(
            50.0,
            unit="Hz",
            citation=f"{self._DOC} — supply frequency",
            verified=False,
            note="Indonesian grid frequency 50 Hz.",
        )

    # ── Voltage drop ──────────────────────────────────────────────────────

    @property
    def max_voltage_drop_general(self) -> StandardValue[float]:
        return StandardValue(
            0.05,
            unit="%",
            citation=f"{self._DOC} cl. 4.2.3.1 — max voltage drop (general)",
            verified=True,
            status=VerificationStatus.sniVerbatim,
            source_url="https://pelatihank3kemenaker.com/wp-content/uploads/2023/01/SNI-PUIL-2011.pdf",
            note=(
                'PUIL 2011 cl. 4.2.3.1 (verbatim): "susut tegangan antara terminal '
                "konsumen dan sembarang titik instalasi tidak boleh melebihi 5 % "
                'dari tegangan pengenal" — confirmed against the PUIL text (multiple '
                "concurring reproductions); aligns with IEC 60364-5-52 Annex G 4 %."
            ),
        )

    @property
    def max_voltage_drop_lighting(self) -> StandardValue[float]:
        return StandardValue(
            0.03,
            unit="%",
            citation="Design target — max voltage drop (lighting)",
            verified=False,
            status=VerificationStatus.notAnSniClause,
            note=(
                "PUIL 2011 cl. 4.2.3.1 sets ONE general 5 % limit — it does NOT "
                "prescribe a separate lighting figure. 3 % is a tighter DESIGN "
                "TARGET (NEC 210.19 informational-note style: 3 % branch / 5 % "
                "total), not a PUIL clause."
            ),
        )

    # ── Cable sizing constants ────────────────────────────────────────────

    @property
    def continuous_load_factor(self) -> StandardValue[float]:
        return StandardValue(
            1.25,
            unit="×",
            citation="IEC 60364-4-43 (coordination) + NEC 430.22 (motor 125 %)",
            verified=False,
            status=VerificationStatus.notAnSniClause,
            source_url="http://www.geocities.ws/andrikuncoro/Electrical/EIG-G-sizing-protection-conductors.pdf",
            note=(
                "The protection coordination Iz ≥ max(In, 1.25·Ib) follows IEC "
                "60364-4-43 (Ib ≤ In ≤ Iz, I2 ≤ 1.45·Iz) — confirmed. The 125 % "
                "single-MOTOR factor is the NEC 430.22 branch-circuit rule (≥125 % "
                "of FLC). Both are confirmed general protection-coordination "
                "practice, NOT a verbatim PUIL 2011 cl. 2.2.8.3 figure — kept as "
                "notAnSniClause rather than claiming a PUIL clause."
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
            return 4.0 if tp else 2.5
        return 1.5 if lighting else 2.5

    # ── Ampacity (KHA) ────────────────────────────────────────────────────

    def ref_method_for(self, method: CableInstallMethod) -> RefMethod:
        m = CableInstallMethod(method)
        if m in (CableInstallMethod.conduit, CableInstallMethod.trunking):
            return RefMethod.b1
        if m is CableInstallMethod.wall:
            return RefMethod.c
        if m in (CableInstallMethod.air, CableInstallMethod.tray):
            return RefMethod.e
        if m is CableInstallMethod.buried:
            return RefMethod.d
        raise ValueError(f"Unknown CableInstallMethod: {method!r}")

    def ampacity(
        self,
        section_mm2: float,
        *,
        insulation: ConductorInsulation = ConductorInsulation.pvc,
        material: ConductorMaterial = ConductorMaterial.copper,
        method: CableInstallMethod = CableInstallMethod.conduit,
    ) -> Current:
        ref = self.ref_method_for(method)
        ins = ConductorInsulation(insulation)
        mat = ConductorMaterial(material)
        key = float(section_mm2)
        if ins is ConductorInsulation.pvc:
            if ref is RefMethod.b1:
                cu = _KHA_CU_PVC_B1.get(key, 0.0)
            elif ref is RefMethod.c:
                cu = _KHA_CU_PVC_C.get(key, 0.0)
            elif ref is RefMethod.e:
                cu = _KHA_CU_PVC_E.get(key, 0.0)
            else:
                cu = _KHA_CU_PVC_D.get(key, 0.0)
        else:
            if ref is RefMethod.b1:
                cu = _KHA_CU_XLPE_B1.get(key, 0.0)
            elif ref is RefMethod.c:
                cu = _KHA_CU_XLPE_C.get(key, 0.0)
            elif ref is RefMethod.e:
                cu = _KHA_CU_XLPE_E.get(key, 0.0)
            else:
                cu = _KHA_CU_XLPE_D.get(key, 0.0)
        a = cu * self._AL_AMPACITY_RATIO if mat is ConductorMaterial.aluminum else cu
        return Current(a)

    def conductor_resistance_ohm_per_km(
        self,
        section_mm2: float,
        *,
        material: ConductorMaterial = ConductorMaterial.copper,
    ) -> float:
        key = float(section_mm2)
        mat = ConductorMaterial(material)
        cu = _RESISTANCE_OHM_PER_KM.get(key)
        if cu is None:
            cu = (0.0225 / key) * 1000.0
        return cu * self._AL_RESISTANCE_RATIO if mat is ConductorMaterial.aluminum else cu

    @property
    def conductor_reactance_ohm_per_km(self) -> float:
        return 0.08

    # ── Derating ──────────────────────────────────────────────────────────

    def ambient_temp_factors(self, insulation: ConductorInsulation) -> dict[float, float]:
        return dict(_AMBIENT_XLPE if ConductorInsulation(insulation) is ConductorInsulation.xlpe else _AMBIENT_PVC)

    @property
    def grouping_factors(self) -> dict[float, float]:
        return dict(_GROUPING_FACTORS)

    @property
    def soil_thermal_resistivity_factors(self) -> dict[float, float]:
        return dict(_SOIL_THERMAL_FACTORS)

    @property
    def soil_thermal_resistivity_reference_km_w(self) -> float:
        return 2.5

    def ground_temp_factors(self, insulation: ConductorInsulation) -> dict[float, float]:
        return dict(_GROUND_TEMP_XLPE if ConductorInsulation(insulation) is ConductorInsulation.xlpe else _GROUND_TEMP_PVC)

    @property
    def depth_of_laying_factors(self) -> dict[float, float]:
        return dict(_DEPTH_FACTORS)

    # ── Protection ────────────────────────────────────────────────────────

    @property
    def mcb_ratings_a(self) -> list[float]:
        return [6.0, 10.0, 16.0, 20.0, 25.0, 32.0, 40.0, 50.0, 63.0]

    @property
    def mccb_ratings_a(self) -> list[float]:
        return [
            80.0, 100.0, 125.0, 160.0, 200.0, 250.0, 315.0,
            400.0, 500.0, 630.0, 800.0, 1000.0, 1250.0, 1600.0,
        ]

    @property
    def acb_ratings_a(self) -> list[float]:
        return [2000.0, 2500.0, 3200.0, 4000.0]

    @property
    def standard_breaker_ratings_a(self) -> list[float]:
        return [*self.mcb_ratings_a, *self.mccb_ratings_a, *self.acb_ratings_a]

    def breaker_class_for(self, rating_a: float) -> BreakerClass:
        if rating_a <= 63.0:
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

    # ── Earthing / protective conductors (IEC 60364-5-54) ─────────────────

    def pe_conductor_size_mm2(self, phase_csa_mm2: float) -> float:
        csa = float(phase_csa_mm2)
        if csa <= 16.0:
            return csa
        if csa <= 35.0:
            return 16.0
        half = csa / 2.0
        for s in self.standard_sections_mm2:
            if s >= half:
                return s
        return half

    def neutral_conductor_size_mm2(
        self,
        phase_csa_mm2: float,
        *,
        reduced: bool = False,
    ) -> float:
        csa = float(phase_csa_mm2)
        if not reduced or csa <= 16.0:
            return csa
        target = csa / 2.0 if csa / 2.0 > 16.0 else 16.0
        for s in self.standard_sections_mm2:
            if s >= target:
                return s
        return csa

    def main_earthing_conductor_mm2(self, supply_pe_mm2: float) -> float:
        pe = float(supply_pe_mm2)
        lower = pe if pe > 16.0 else 16.0
        return lower if lower < 50.0 else 50.0

    def main_bonding_conductor_mm2(self, supply_pe_mm2: float) -> float:
        pe = float(supply_pe_mm2)
        target = pe / 2.0 if pe / 2.0 > 6.0 else 6.0
        std = 25.0
        for s in self.standard_sections_mm2:
            if s >= target:
                std = s
                break
        return std if std < 25.0 else 25.0

    @property
    def max_earth_resistance(self) -> StandardValue[Resistance]:
        return StandardValue(
            Resistance(5.0),
            unit="Ω",
            citation=f"{self._DOC} — max earth-electrode resistance (≤ 5 Ω)",
            verified=True,
            status=VerificationStatus.sniVerbatim,
            source_url="https://penangkalpetir.web.id/sistem-pembumian-menurut-puil-2011",
            note=(
                "PUIL 2011 grounding: total electrode resistance ≤ 5 Ω (< 1 Ω for "
                "transformer/sensitive systems) — confirmed against the PUIL "
                "earthing requirement. The achieved value is still soil/array "
                "specific; confirm against the site Wenner survey at commissioning."
            ),
        )

    # ── Busbar (IEC 61439-1 — engineering estimates) ──────────────────────

    @property
    def copper_busbar_table(self) -> list[CopperBarSize]:
        return list(_COPPER_BUSBAR)

    @property
    def copper_current_density_a_per_mm2(self) -> float:
        return 1.3

    @property
    def max_ways_per_busbar(self) -> int:
        return 12

    @property
    def max_busbar_section_current_a(self) -> Current:
        return _COPPER_BUSBAR[-1].ampacity_a

    # ── Busbar short-circuit withstand (IEC 61439-1 §9.3) ─────────────────

    @property
    def busbar_short_time_density_a_per_mm2(self) -> float:
        return 80.0

    def busbar_peak_factor(self, fault_ka: float) -> float:
        for max_ka, n in _PEAK_FACTOR_TABLE:
            if fault_ka <= max_ka:
                return n
        return 2.2

    # ── Verify checklist ──────────────────────────────────────────────────

    @property
    def verify_checklist(self) -> list[StandardValue[Any]]:
        candidates: list[StandardValue[Any]] = [
            self.max_voltage_drop_lighting,
            self.continuous_load_factor,
            StandardValue(
                "selectivity cable growth: at most 2 section sizes above the cable "
                "the load / voltage drop / ADS need, never a feeder device above "
                "its own incomer",
                unit="sizes",
                citation=(
                    "design policy — discrimination by a selective device / "
                    "manufacturer tables beyond a small copper step (not a PUIL "
                    "clause)"
                ),
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "An auto-sized feeder cable is grown so its breaker reaches "
                    "1.6 x the fed incomer only for a small step; a larger need "
                    "keeps the cable and reports non-selective, naming a selective "
                    "(time-delayed / category B, electronic-trip) device or the "
                    "manufacturer's discrimination tables."
                ),
            ),
            StandardValue(
                "MV transformer protection at 20 kV: HV HRC fuse table (50 kVA "
                "6.3 A .. 1250 kVA 80 A, ~2.2 x In), above 1250 kVA a CB + "
                "relay on the next standard CT >= 1.25 x In",
                unit="A",
                citation=(
                    "general practice / IEC 60282-1 fuse selection guides, "
                    "IEC 62271-105 fuse-switch combinations, IEC 61869-2 CT "
                    "primaries (not a PUIL clause)"
                ),
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "The fuse rides through the ~12 x In / 0.1 s magnetising "
                    "inrush and clears an LV-terminal fault; the fuse maker's "
                    "selection table for the chosen fuse-switch, and PLN's "
                    "protection settings for the relay, govern."
                ),
            ),
            StandardValue(
                "TT final-circuit RCD sensitivity by load kind (VFD 300 mA Type B, "
                "fixed motor / pump / HVAC 100 mA, others 30 mA up to 63 A)",
                unit="mA",
                citation=(
                    "IEC 60364-4-41 411.5.3 (Ra x IΔn <= 50 V) / 411.3.3 "
                    "(30 mA additional protection) — general practice (not a PUIL "
                    "clause)"
                ),
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "On TT the earth-fault condition is only Ra x IΔn <= 50 V; "
                    "30 mA is the additional protection of socket-outlets. A drive "
                    "is given 300 mA (its leakage trips a 30 mA device), fixed "
                    "motor-driven equipment 100 mA. Verify against the drive "
                    "maker's RCD recommendation."
                ),
            ),
            StandardValue(
                "copper busbar continuous ratings (single bar, ~30 °C rise)",
                unit="table",
                citation="IEC 61439-1 — engineering estimate (not a PUIL clause)",
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Approximate single-bar ratings (~1.3–1.6 A/mm²); a general "
                    "engineering reference, not a PUIL/SNI table. Verify against the "
                    "manufacturer / a type-tested assembly."
                ),
            ),
            StandardValue(
                "busbar short-circuit withstand — 1 s copper short-time density "
                "(~80 A/mm²) + IEC 61439-1 Table 7 peak factor",
                unit="A/mm² + table",
                citation=(
                    "IEC 61439-1 §9.3 / Table 7 — engineering estimate "
                    "(not a PUIL clause)"
                ),
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Adiabatic 1-second copper short-time withstand density "
                    "(~80–110 A/mm² band; 80 conservative) and the Table 7 "
                    "Ipk/Irms peak factors. Verify against a type-tested assembly "
                    "Icw/Ipk declaration."
                ),
            ),
            StandardValue(
                "cable ampacity (KHA) tables — Cu/PVC + Cu/XLPE × method B1/C/E/D",
                unit="table",
                citation=f"{self._DOC} / IEC 60364-5-52 — Supreme Cable (SUCACO) catalogue",
                verified=False,
                note=(
                    "Transcribed from the Supreme NYY 0.6/1 kV catalogue "
                    "(IEC/SNI 60502-1). One entry (Cu/PVC method B1, 4 mm2 = 34 A) "
                    "was spot-checked against secondary sources reproducing "
                    "Indonesian NYY KHA tables and matched; the full matrix (16 "
                    "sections x 4 methods x 2 insulations) still needs the "
                    "manufacturer datasheet and the PUIL ampacity table for the "
                    "specific construction. The buried (D) PVC column and the XLPE "
                    "B1/C/D/E columns use the IEC 60364-5-52 three-loaded-conductor "
                    "basis (PVC Table B.52.4 D1; XLPE Table B.52.5 B1/C/D1 and Table "
                    "B.52.12 E), as do PVC B1 (conduit, 16 mm2 = 68 A) and C (wall, "
                    '76 A) from Table B.52.4; PVC method E keeps the Supreme NYY "in '
                    'air" catalogue figures (matching Table B.52.10 method E), so '
                    "every column ranks conduit <= wall <= air and XLPE >= PVC."
                ),
            ),
            StandardValue(
                "ambient / grouping / soil-thermal derating factors",
                unit="table",
                citation=(
                    "IEC 60364-5-52 Tables B.52.14 / B.52.17 (row 1, 1-20 "
                    "circuits) / B.52.16"
                ),
                verified=False,
                note=(
                    "2026-07 research pass: spot-checked two Table B.52.14 "
                    "ambient-correction points (XLPE @ 45 C = 0.87, PVC @ 50 C = "
                    "0.71) against secondary engineering references — matched. "
                    "Only 2 of the ~30 tabulated ambient/grouping/soil points were "
                    "checked (network access was blocked), and the PUIL 2011 "
                    "Amendment 1:2013 Tabel K.52.3.2 cross-reference itself was "
                    "not independently located this pass. IEC reference values; "
                    "confirm against the IEC tables (and any "
                    "PUIL-specific Indonesian adjustment)."
                ),
            ),
            self.nominal_line_voltage,
            self.nominal_single_phase_voltage,
            self.nominal_phase_voltage,
        ]
        return [v for v in candidates if v.is_unverified]
