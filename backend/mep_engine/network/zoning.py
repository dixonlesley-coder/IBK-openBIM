"""Pressure-zoning module for a downfeed (top-fed) water-supply system.

Ported verbatim from packages/mechx_engine/lib/network/zoning.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from ..geometry.building import BuildingLevels, MountingHeights
from ..hydraulics import head_from_pressure, pressure_from_head
from ..units import Head, Length, Pressure


@dataclass(frozen=True, init=False, slots=True)
class PressureZone:
    """A contiguous band of floors served by a single pressure zone in a downfeed system."""

    top_floor_index: int
    bottom_floor_index: int

    def __init__(
        self,
        top_floor_index: int | None = None,
        bottom_floor_index: int | None = None,
        *,
        topFloorIndex: int | None = None,
        bottomFloorIndex: int | None = None,
    ) -> None:
        t = top_floor_index if top_floor_index is not None else topFloorIndex
        b = bottom_floor_index if bottom_floor_index is not None else bottomFloorIndex
        if t is None or b is None:
            raise TypeError(
                "PressureZone requires top_floor_index/topFloorIndex and bottom_floor_index/bottomFloorIndex"
            )
        object.__setattr__(self, "top_floor_index", int(t))
        object.__setattr__(self, "bottom_floor_index", int(b))

    @property
    def topFloorIndex(self) -> int:
        return self.top_floor_index

    @property
    def bottomFloorIndex(self) -> int:
        return self.bottom_floor_index

    @property
    def floors(self) -> list[int]:
        return list(range(self.bottom_floor_index, self.top_floor_index + 1))

    def __str__(self) -> str:
        return (
            f"PressureZone(top: {self.top_floor_index}, "
            f"bottom: {self.bottom_floor_index})"
        )


def max_zone_height_metres(max_static: Pressure) -> float:
    """Maximum vertical height (metres) a single downfeed pressure zone may span."""
    return head_from_pressure(max_static).meters


maxZoneHeightMetres = max_zone_height_metres


kPrvFrictionMarginKpa: float = 30.0
K_PRV_FRICTION_MARGIN_KPA: float = kPrvFrictionMarginKpa


def default_prv_setpoint(
    *,
    target_residual: Pressure | None = None,
    targetResidual: Pressure | None = None,
    max_fixture_static: Pressure | None = None,
    maxFixtureStatic: Pressure | None = None,
) -> Pressure:
    """Setpoint a downfeed PRV holds: target residual + kPrvFrictionMarginKpa (clamped)."""
    tr = target_residual if target_residual is not None else targetResidual
    mfs = max_fixture_static if max_fixture_static is not None else maxFixtureStatic
    if tr is None or mfs is None:
        raise TypeError(
            "default_prv_setpoint requires target_residual/targetResidual and max_fixture_static/maxFixtureStatic"
        )
    window = mfs.pascals - tr.pascals
    margin = (
        max(0.0, min(kPrvFrictionMarginKpa * 1000.0, window / 2.0))
        if window > 0.0
        else 0.0
    )
    return Pressure(tr.pascals + margin)


defaultPrvSetpoint = default_prv_setpoint


@dataclass(frozen=True, init=False, slots=True)
class DownfeedZoneStatic:
    """Static-pressure profile of one downfeed zone fed through a PRV (or tank)."""

    zone: PressureZone
    top_residual: Pressure
    bottom_static: Pressure
    within_limit: bool
    via_prv: bool = True

    def __init__(
        self,
        *,
        zone: PressureZone,
        top_residual: Pressure | None = None,
        topResidual: Pressure | None = None,
        bottom_static: Pressure | None = None,
        bottomStatic: Pressure | None = None,
        within_limit: bool | None = None,
        withinLimit: bool | None = None,
        via_prv: bool | None = None,
        viaPrv: bool | None = None,
    ) -> None:
        tr = top_residual if top_residual is not None else topResidual
        bs = bottom_static if bottom_static is not None else bottomStatic
        wl = within_limit if within_limit is not None else withinLimit
        vp = (
            via_prv
            if via_prv is not None
            else (viaPrv if viaPrv is not None else True)
        )
        if tr is None or bs is None or wl is None:
            raise TypeError(
                "DownfeedZoneStatic requires zone, top_residual, bottom_static, and within_limit"
            )
        object.__setattr__(self, "zone", zone)
        object.__setattr__(self, "top_residual", tr)
        object.__setattr__(self, "bottom_static", bs)
        object.__setattr__(self, "within_limit", bool(wl))
        object.__setattr__(self, "via_prv", bool(vp))

    @property
    def topResidual(self) -> Pressure:
        return self.top_residual

    @property
    def bottomStatic(self) -> Pressure:
        return self.bottom_static

    @property
    def withinLimit(self) -> bool:
        return self.within_limit

    @property
    def viaPrv(self) -> bool:
        return self.via_prv


def downfeed_zone_statics(
    *,
    building: BuildingLevels,
    zones: Sequence[PressureZone],
    prv_setpoint: Pressure | None = None,
    prvSetpoint: Pressure | None = None,
    max_static: Pressure | None = None,
    maxStatic: Pressure | None = None,
    mounting: MountingHeights | None = None,
    tank_elevation: Length | None = None,
    tankElevation: Length | None = None,
    tank_elevation_by_floor: Mapping[int, Length] | None = None,
    tankElevationByFloor: Mapping[int, Length] | None = None,
) -> list[DownfeedZoneStatic]:
    """For each downfeed zone, the static pressure at its lowest fixture."""
    ps = prv_setpoint if prv_setpoint is not None else prvSetpoint
    ms = max_static if max_static is not None else maxStatic
    if ps is None or ms is None:
        raise TypeError(
            "downfeed_zone_statics requires prv_setpoint/prvSetpoint and max_static/maxStatic"
        )
    m = mounting if mounting is not None else MountingHeights()
    te = tank_elevation if tank_elevation is not None else tankElevation
    te_by_floor = (
        tank_elevation_by_floor
        if tank_elevation_by_floor is not None
        else tankElevationByFloor
    )

    out: list[DownfeedZoneStatic] = []
    for i, z in enumerate(zones):
        feed = building.ceiling_elevation_of(z.top_floor_index, m).meters
        bottom = building.fixture_elevation_of(z.bottom_floor_index, m).meters
        if te is not None and (i == 0 or z.top_floor_index >= building.level_count - 1):
            t_top = (
                te_by_floor[z.top_floor_index]
                if (te_by_floor is not None and z.top_floor_index in te_by_floor)
                else te
            ).meters
            t_bottom = (
                te_by_floor[z.bottom_floor_index]
                if (te_by_floor is not None and z.bottom_floor_index in te_by_floor)
                else te
            ).meters
            top = pressure_from_head(Head(max(0.0, t_top - feed)))
            bottom_static = pressure_from_head(Head(max(0.0, t_bottom - bottom)))
            out.append(
                DownfeedZoneStatic(
                    zone=z,
                    top_residual=top,
                    bottom_static=bottom_static,
                    within_limit=bottom_static.pascals <= ms.pascals,
                    via_prv=False,
                )
            )
            continue
        span = max(0.0, feed - bottom)
        bottom_static = Pressure(ps.pascals + pressure_from_head(Head(span)).pascals)
        out.append(
            DownfeedZoneStatic(
                zone=z,
                top_residual=ps,
                bottom_static=bottom_static,
                within_limit=bottom_static.pascals <= ms.pascals,
            )
        )
    return out


downfeedZoneStatics = downfeed_zone_statics


def compute_downfeed_zones(
    *,
    building: BuildingLevels,
    max_static_pressure: Pressure | None = None,
    maxStaticPressure: Pressure | None = None,
    mounting: MountingHeights | None = None,
    tank_elevation: Length | None = None,
    tankElevation: Length | None = None,
    max_fixture_static: Pressure | None = None,
    maxFixtureStatic: Pressure | None = None,
    lowest_served_floor: int = 0,
    lowestServedFloor: int | None = None,
    highest_served_floor: int | None = None,
    highestServedFloor: int | None = None,
    tank_elevation_by_floor: Mapping[int, Length] | None = None,
    tankElevationByFloor: Mapping[int, Length] | None = None,
) -> list[PressureZone]:
    """Partition [building] into downfeed pressure zones ordered top -> bottom."""
    msp = max_static_pressure if max_static_pressure is not None else maxStaticPressure
    if msp is None:
        raise TypeError("compute_downfeed_zones requires max_static_pressure/maxStaticPressure")
    assert building.level_count > 0, "building must have at least one floor"
    m = mounting if mounting is not None else MountingHeights()
    te = tank_elevation if tank_elevation is not None else tankElevation
    mfs = max_fixture_static if max_fixture_static is not None else maxFixtureStatic
    lsf = lowestServedFloor if lowestServedFloor is not None else lowest_served_floor
    hsf = (
        highest_served_floor
        if highest_served_floor is not None
        else highestServedFloor
    )
    te_by_floor = (
        tank_elevation_by_floor
        if tank_elevation_by_floor is not None
        else tankElevationByFloor
    )

    low = max(0, min(lsf, building.level_count - 1))
    raw_high = hsf if hsf is not None else (building.level_count - 1)
    high = max(low, min(raw_high, building.level_count - 1))

    max_height = max_zone_height_metres(msp)
    zones: list[PressureZone] = []

    zone_top = high
    start = high

    if te is not None and mfs is not None:
        tank_span = max_zone_height_metres(mfs)
        top = high
        bottom = top
        for f in range(top - 1, low - 1, -1):
            t_elev = (
                te_by_floor[f]
                if (te_by_floor is not None and f in te_by_floor)
                else te
            )
            head = t_elev.meters - building.fixture_elevation_of(f, m).meters
            if head > tank_span:
                break
            bottom = f
        zones.append(PressureZone(top, bottom))
        if bottom == low:
            return zones
        zone_top = bottom - 1
        start = bottom - 1

    for f in range(start, low - 1, -1):
        span = (
            building.ceiling_elevation_of(zone_top, m).meters
            - building.fixture_elevation_of(f, m).meters
        )
        if span > max_height and f < zone_top:
            zones.append(PressureZone(zone_top, f + 1))
            zone_top = f
        if f == low:
            zones.append(PressureZone(zone_top, low))

    return zones


computeDownfeedZones = compute_downfeed_zones
