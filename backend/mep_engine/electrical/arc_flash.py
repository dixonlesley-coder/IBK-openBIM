"""Arc-flash / incident-energy estimate (A8 advanced pass — Ralph Lee method + NFPA 70E PPE).

Ported verbatim from packages/mechx_engine/lib/electrical/arc_flash.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

from ..standards.profile import _DartStrEnum
from ..units import Current


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(v: float, dp: int) -> float:
    f = 10.0 ** dp
    return _dart_round_int(v * f) / f


def _num(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == math.trunc(vf):
        return str(int(vf))
    return str(vf)


joules_per_calorie: float = 4.184
joulesPerCalorie: float = joules_per_calorie

default_working_distance_mm: float = 455.0
defaultWorkingDistanceMm: float = default_working_distance_mm

default_gap_mm: float = 18.0
defaultGapMm: float = default_gap_mm

arc_flash_boundary_ie_cal_cm2: float = 1.2
arcFlashBoundaryIeCalCm2: float = arc_flash_boundary_ie_cal_cm2

no_safe_ppe_cal_cm2: float = 40.0
noSafePpeCalCm2: float = no_safe_ppe_cal_cm2


class PpeCategory(_DartStrEnum):
    """NFPA 70E PPE category bands, ascending by incident-energy ceiling (cal/cm2)."""
    none = "none"
    cat1 = "cat1"
    cat2 = "cat2"
    cat3 = "cat3"
    cat4 = "cat4"
    noSafePpe = "noSafePpe"

    @property
    def label(self) -> str:
        if self is PpeCategory.none:
            return "No arc-rated PPE (<1.2 cal/cm2)"
        if self is PpeCategory.cat1:
            return "CAT 1 (<=4 cal/cm2)"
        if self is PpeCategory.cat2:
            return "CAT 2 (<=8 cal/cm2)"
        if self is PpeCategory.cat3:
            return "CAT 3 (<=25 cal/cm2)"
        if self is PpeCategory.cat4:
            return "CAT 4 (<=40 cal/cm2)"
        return "No safe PPE - de-energize"


def ppe_category_for(incident_energy_cal_cm2: float) -> PpeCategory:
    """Map an incident energy (cal/cm2) to an NFPA 70E PPE category."""
    ie = float(incident_energy_cal_cm2)
    if ie > no_safe_ppe_cal_cm2:
        return PpeCategory.noSafePpe
    if ie <= arc_flash_boundary_ie_cal_cm2:
        return PpeCategory.none
    if ie <= 4.0:
        return PpeCategory.cat1
    if ie <= 8.0:
        return PpeCategory.cat2
    if ie <= 25.0:
        return PpeCategory.cat3
    return PpeCategory.cat4


ppeCategoryFor = ppe_category_for


@dataclass(frozen=True, init=False, slots=True)
class ArcFlashResult:
    """Result of an arc-flash incident-energy screen."""
    incident_energy_cal_cm2: float
    working_distance_mm: float
    clearing_time_s: float
    gap_mm: float
    ppe_category: PpeCategory
    arc_flash_boundary_mm: float
    note: str
    verify_items: list[str]

    def __init__(
        self,
        incident_energy_cal_cm2: float | None = None,
        working_distance_mm: float | None = None,
        clearing_time_s: float | None = None,
        gap_mm: float | None = None,
        ppe_category: PpeCategory | None = None,
        arc_flash_boundary_mm: float | None = None,
        note: str = "",
        verify_items: Sequence[str] | None = None,
        *,
        incidentEnergyCalCm2: float | None = None,
        workingDistanceMm: float | None = None,
        clearingTimeS: float | None = None,
        gapMm: float | None = None,
        ppeCategory: PpeCategory | None = None,
        arcFlashBoundaryMm: float | None = None,
        verifyItems: Sequence[str] | None = None,
    ) -> None:
        ie = incidentEnergyCalCm2 if incidentEnergyCalCm2 is not None else incident_energy_cal_cm2
        wd = workingDistanceMm if workingDistanceMm is not None else working_distance_mm
        ct = clearingTimeS if clearingTimeS is not None else clearing_time_s
        gm = gapMm if gapMm is not None else gap_mm
        pc = ppeCategory if ppeCategory is not None else ppe_category
        afb = arcFlashBoundaryMm if arcFlashBoundaryMm is not None else arc_flash_boundary_mm
        vi = verifyItems if verifyItems is not None else (verify_items if verify_items is not None else ())
        if ie is None or wd is None or ct is None or gm is None or pc is None or afb is None:
            raise TypeError("ArcFlashResult missing required arguments")
        object.__setattr__(self, "incident_energy_cal_cm2", float(ie))
        object.__setattr__(self, "working_distance_mm", float(wd))
        object.__setattr__(self, "clearing_time_s", float(ct))
        object.__setattr__(self, "gap_mm", float(gm))
        object.__setattr__(self, "ppe_category", PpeCategory(pc))
        object.__setattr__(self, "arc_flash_boundary_mm", float(afb))
        object.__setattr__(self, "note", str(note))
        object.__setattr__(self, "verify_items", [str(v) for v in vi])

    @property
    def incidentEnergyCalCm2(self) -> float:
        return self.incident_energy_cal_cm2

    @property
    def workingDistanceMm(self) -> float:
        return self.working_distance_mm

    @property
    def clearingTimeS(self) -> float:
        return self.clearing_time_s

    @property
    def gapMm(self) -> float:
        return self.gap_mm

    @property
    def ppeCategory(self) -> PpeCategory:
        return self.ppe_category

    @property
    def arcFlashBoundaryMm(self) -> float:
        return self.arc_flash_boundary_mm

    @property
    def verifyItems(self) -> list[str]:
        return self.verify_items


def _lee_incident_energy_cal_cm2(
    *,
    voltage_v: float,
    bolted_fault_a: float,
    arcing_time_s: float,
    distance_mm: float,
) -> float:
    if distance_mm <= 0.0:
        return math.inf
    v_kv = voltage_v / 1000.0
    i_ka = bolted_fault_a / 1000.0
    e_j = (2.142e6 * v_kv * i_ka * arcing_time_s) / (distance_mm * distance_mm)
    return e_j / joules_per_calorie


def estimate_arc_flash(
    *,
    fault_ka: Current | None = None,
    clearing_time_s: float | None = None,
    voltage_v: float = 400.0,
    working_distance_mm: float = default_working_distance_mm,
    gap_mm: float = default_gap_mm,
    faultkA: Current | None = None,
    clearingTimeS: float | None = None,
    voltageV: float | None = None,
    workingDistanceMm: float | None = None,
    gapMm: float | None = None,
) -> ArcFlashResult | None:
    """Estimate incident energy, PPE category and arc-flash boundary at a bus."""
    fka = faultkA if faultkA is not None else fault_ka
    cts_raw = clearingTimeS if clearingTimeS is not None else clearing_time_s
    if fka is None or cts_raw is None:
        raise TypeError("estimate_arc_flash requires fault_ka/faultkA and clearing_time_s/clearingTimeS")

    cts = float(cts_raw)
    vv = float(voltageV if voltageV is not None else voltage_v)
    wd = float(workingDistanceMm if workingDistanceMm is not None else working_distance_mm)
    gm = float(gapMm if gapMm is not None else gap_mm)
    bolted_fault_a = fka.amperes

    if bolted_fault_a <= 0.0 or vv <= 0.0 or cts <= 0.0:
        return None

    ie = _lee_incident_energy_cal_cm2(
        voltage_v=vv,
        bolted_fault_a=bolted_fault_a,
        arcing_time_s=cts,
        distance_mm=wd,
    )
    incident_energy = _round(ie, 2)
    boundary = _round(wd * math.sqrt(incident_energy / arc_flash_boundary_ie_cal_cm2), 0)
    category = ppe_category_for(incident_energy)

    note = (
        f"Lee-method estimate at {_num(wd)} mm, {_num(cts)} s "
        f"clearing - {category.label}. SIMPLIFIED screen, not a full IEEE 1584 study."
    )
    if incident_energy > no_safe_ppe_cal_cm2:
        note = (
            f"Incident energy {incident_energy} cal/cm2 exceeds "
            f"{_num(no_safe_ppe_cal_cm2)} cal/cm2 - no listed PPE; de-energize or reduce "
            "clearing time (instantaneous setting / zone-selective interlocking / "
            f"current-limiting device). {note}"
        )
    elif incident_energy > 8.0:
        note = (
            "High incident energy - reduce clearing time (instantaneous / "
            "zone-selective interlocking) or a current-limiting device to lower the "
            f"PPE category. {note}"
        )

    return ArcFlashResult(
        incident_energy_cal_cm2=incident_energy,
        working_distance_mm=wd,
        clearing_time_s=cts,
        gap_mm=gm,
        ppe_category=category,
        arc_flash_boundary_mm=boundary,
        note=note,
        verify_items=[
            "Arc-flash uses AMERICAN consensus standards (Ralph Lee / IEEE 1584-2018 "
            "incident energy, NFPA 70E PPE categories) - NOT SNI or PUIL. This is "
            "a SIMPLIFIED design risk screen, not a full IEEE 1584 study; confirm "
            "with measured electrode geometry, enclosure size and device "
            "time-current curves."
        ],
    )


estimateArcFlash = estimate_arc_flash
