"""IEC 62305-2 lightning risk screening (A8 advanced pass).

Ported verbatim from packages/mechx_engine/lib/electrical/lightning.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

from ..standards.profile import _DartStrEnum


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(v: float, dp: int) -> float:
    f = 10.0 ** dp
    return _dart_round_int(v * f) / f


def _dart_double_str(v: float) -> str:
    vf = float(v)
    if not math.isfinite(vf):
        return str(vf)
    if vf == 0.0:
        return "0.0"
    if 1e-6 <= abs(vf) < 1e-4:
        s = f"{vf:.12f}".rstrip("0")
        return s + "0" if s.endswith(".") else s
    return str(vf)


default_ground_flash_density: float = 12.0
defaultGroundFlashDensity: float = default_ground_flash_density

tolerable_events_per_year: float = 1e-3
tolerableEventsPerYear: float = tolerable_events_per_year

level_i_efficiency: float = 0.98
levelIEfficiency: float = level_i_efficiency


class LpsLevel(_DartStrEnum):
    """LPS protection levels in descending required efficiency."""
    i = "i"
    ii = "ii"
    iii = "iii"
    iv = "iv"

    @property
    def label(self) -> str:
        if self is LpsLevel.i:
            return "I"
        if self is LpsLevel.ii:
            return "II"
        if self is LpsLevel.iii:
            return "III"
        return "IV"


def lps_level_for_efficiency(e: float) -> LpsLevel | None:
    """Map required protection efficiency E to an LPS level (IEC 62305-1 Table 6)."""
    ef = float(e)
    if ef <= 0.0:
        return None
    if ef > 0.95:
        return LpsLevel.i
    if ef > 0.9:
        return LpsLevel.ii
    if ef > 0.8:
        return LpsLevel.iii
    return LpsLevel.iv


lpsLevelForEfficiency = lps_level_for_efficiency


def collection_area(length_m: float, width_m: float, height_m: float) -> float:
    """Collection area Ad for an isolated rectangular structure L x W x H (IEC 62305-2 A.2)."""
    lm = float(length_m)
    wm = float(width_m)
    h3 = 3.0 * float(height_m)
    return lm * wm + 2.0 * h3 * (lm + wm) + math.pi * h3 * h3


collectionArea = collection_area


@dataclass(frozen=True, init=False, slots=True)
class LightningRisk:
    """Result of a lightning risk screen."""
    collection_area_m2: float
    ground_flash_density: float
    events_per_year: float
    tolerable_per_year: float
    lps_required: bool
    efficiency: float
    level: LpsLevel | None
    beyond_level_i: bool
    note: str
    verify_items: list[str]

    def __init__(
        self,
        collection_area_m2: float | None = None,
        ground_flash_density: float | None = None,
        events_per_year: float | None = None,
        tolerable_per_year: float | None = None,
        lps_required: bool | None = None,
        efficiency: float | None = None,
        level: LpsLevel | None = None,
        beyond_level_i: bool = False,
        note: str = "",
        verify_items: Sequence[str] | None = None,
        *,
        collectionAreaM2: float | None = None,
        groundFlashDensity: float | None = None,
        eventsPerYear: float | None = None,
        tolerablePerYear: float | None = None,
        lpsRequired: bool | None = None,
        beyondLevelI: bool | None = None,
        verifyItems: Sequence[str] | None = None,
    ) -> None:
        ca = collectionAreaM2 if collectionAreaM2 is not None else collection_area_m2
        gfd = groundFlashDensity if groundFlashDensity is not None else ground_flash_density
        epy = eventsPerYear if eventsPerYear is not None else events_per_year
        tpy = tolerablePerYear if tolerablePerYear is not None else tolerable_per_year
        lr = lpsRequired if lpsRequired is not None else lps_required
        bli = beyondLevelI if beyondLevelI is not None else beyond_level_i
        vi = verifyItems if verifyItems is not None else (verify_items if verify_items is not None else ())
        if ca is None or gfd is None or epy is None or tpy is None or lr is None or efficiency is None:
            raise TypeError("LightningRisk missing required arguments")
        object.__setattr__(self, "collection_area_m2", float(ca))
        object.__setattr__(self, "ground_flash_density", float(gfd))
        object.__setattr__(self, "events_per_year", float(epy))
        object.__setattr__(self, "tolerable_per_year", float(tpy))
        object.__setattr__(self, "lps_required", bool(lr))
        object.__setattr__(self, "efficiency", float(efficiency))
        object.__setattr__(self, "level", LpsLevel(level) if level is not None else None)
        object.__setattr__(self, "beyond_level_i", bool(bli))
        object.__setattr__(self, "note", str(note))
        object.__setattr__(self, "verify_items", [str(v) for v in vi])

    @property
    def collectionAreaM2(self) -> float:
        return self.collection_area_m2

    @property
    def groundFlashDensity(self) -> float:
        return self.ground_flash_density

    @property
    def eventsPerYear(self) -> float:
        return self.events_per_year

    @property
    def tolerablePerYear(self) -> float:
        return self.tolerable_per_year

    @property
    def lpsRequired(self) -> bool:
        return self.lps_required

    @property
    def beyondLevelI(self) -> bool:
        return self.beyond_level_i

    @property
    def verifyItems(self) -> list[str]:
        return self.verify_items


def assess_lightning(
    *,
    ground_flash_density: float | None = None,
    area_m2: float | None = None,
    location_factor: float = 1.0,
    tolerable_per_year: float = tolerable_events_per_year,
    groundFlashDensity: float | None = None,
    areaM2: float | None = None,
    locationFactor: float | None = None,
    tolerablePerYear: float | None = None,
) -> LightningRisk:
    """Screen lightning risk for a structure of collection area area_m2 under ground_flash_density."""
    ng_raw = groundFlashDensity if groundFlashDensity is not None else ground_flash_density
    ad_raw = areaM2 if areaM2 is not None else area_m2
    if ng_raw is None or ad_raw is None:
        raise TypeError("assess_lightning requires ground_flash_density and area_m2")

    ng = float(ng_raw)
    ad = float(ad_raw)
    cd = float(locationFactor if locationFactor is not None else location_factor)
    nc = float(tolerablePerYear if tolerablePerYear is not None else tolerable_per_year)

    nd = ng * ad * cd * 1e-6
    lps_required = nd > nc
    efficiency = 1.0 - nc / nd if lps_required else 0.0
    level = lps_level_for_efficiency(efficiency)
    beyond_level_i = efficiency > level_i_efficiency

    nd_str = _dart_double_str(_round(nd, 4))
    nc_str = _dart_double_str(nc)
    if lps_required:
        extra = (
            f" Level I (E = {_dart_double_str(level_i_efficiency)}) alone does not "
            f"reach the required E = {_dart_double_str(_round(efficiency, 3))} - add "
            "protection measures (coordinated SPD system, mesh refinement, "
            "...) or perform a full IEC 62305-2 risk assessment."
            if beyond_level_i
            else ""
        )
        note = (
            f"Expected direct strikes Nd ~ {nd_str}/yr exceed the tolerable "
            f"{nc_str}/yr - an external LPS to protection level {level.label if level is not None else None} "
            "(IEC 62305) is recommended, plus a coordinated Type 1 SPD at the "
            f"service.{extra}"
        )
    else:
        note = (
            f"Expected direct strikes Nd ~ {nd_str}/yr are within the "
            f"{nc_str}/yr - no external LPS is indicated by the screening; "
            "surge protection still applies."
        ).replace(f"within the {nc_str}/yr", f"within the tolerable {nc_str}/yr")

    return LightningRisk(
        collection_area_m2=_round(ad, 0),
        ground_flash_density=ng,
        events_per_year=_round(nd, 5),
        tolerable_per_year=nc,
        lps_required=lps_required,
        efficiency=_round(efficiency, 3),
        level=level,
        beyond_level_i=beyond_level_i,
        note=note,
        verify_items=[
            "Lightning risk uses the IEC 62305-2 SIMPLIFIED frequency method (Nd vs "
            "Nc) - the international standard, NOT SNI-verbatim, and not a full "
            "IEC 62305-2 risk study (R1...R4). Ground flash density and tolerable "
            "frequency are conservative defaults; confirm Ng for the site."
        ],
    )


assessLightning = assess_lightning
