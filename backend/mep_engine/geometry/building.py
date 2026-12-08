"""Building floor elevations and mounting-height assumptions.

Ported from packages/mechx_engine/lib/geometry/building.dart.
Floor elevations are the single source of truth for vertical (riser) length.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..units import Length


@dataclass(frozen=True, init=False, slots=True)
class MountingHeights:
    """Mounting-height assumptions turning a node's floor + role into an elevation."""
    ceiling_drop: Length
    fixture_height: Length
    air_unit_connection: Length

    def __init__(
        self,
        ceiling_drop: Length | None = None,
        fixture_height: Length | None = None,
        air_unit_connection: Length | None = None,
        *,
        ceilingDrop: Length | None = None,
        fixtureHeight: Length | None = None,
        airUnitConnection: Length | None = None,
    ) -> None:
        cd = ceilingDrop if ceilingDrop is not None else (ceiling_drop if ceiling_drop is not None else Length(0.3))
        fh = fixtureHeight if fixtureHeight is not None else (fixture_height if fixture_height is not None else Length(1.1))
        au = (
            airUnitConnection
            if airUnitConnection is not None
            else (air_unit_connection if air_unit_connection is not None else Length(2.0))
        )
        object.__setattr__(self, "ceiling_drop", cd)
        object.__setattr__(self, "fixture_height", fh)
        object.__setattr__(self, "air_unit_connection", au)

    @property
    def ceilingDrop(self) -> Length:
        return self.ceiling_drop

    @property
    def fixtureHeight(self) -> Length:
        return self.fixture_height

    @property
    def airUnitConnection(self) -> Length:
        return self.air_unit_connection

    def copy_with(
        self,
        ceiling_drop: Length | None = None,
        fixture_height: Length | None = None,
        air_unit_connection: Length | None = None,
        *,
        ceilingDrop: Length | None = None,
        fixtureHeight: Length | None = None,
        airUnitConnection: Length | None = None,
    ) -> MountingHeights:
        cd = ceilingDrop if ceilingDrop is not None else ceiling_drop
        fh = fixtureHeight if fixtureHeight is not None else fixture_height
        au = airUnitConnection if airUnitConnection is not None else air_unit_connection
        return MountingHeights(
            ceiling_drop=cd if cd is not None else self.ceiling_drop,
            fixture_height=fh if fh is not None else self.fixture_height,
            air_unit_connection=au if au is not None else self.air_unit_connection,
        )

    copyWith = copy_with


_DEFAULT_MOUNTING = MountingHeights()


@dataclass(frozen=True, slots=True)
class Floor:
    """One building level with its floor-to-floor height."""
    name: str
    height: Length

    def copy_with(
        self,
        name: str | None = None,
        height: Length | None = None,
    ) -> Floor:
        return Floor(
            name=name if name is not None else self.name,
            height=height if height is not None else self.height,
        )

    copyWith = copy_with


@dataclass(frozen=True, init=False, slots=True)
class BuildingLevels:
    """Ordered building levels (index 0 = lowest)."""
    floors: list[Floor]
    ground_index: int

    def __init__(
        self,
        floors: Sequence[Floor],
        ground_index: int = 0,
        *,
        groundIndex: int | None = None,
    ) -> None:
        gi = groundIndex if groundIndex is not None else ground_index
        object.__setattr__(self, "floors", list(floors))
        object.__setattr__(self, "ground_index", int(gi))

    @property
    def groundIndex(self) -> int:
        return self.ground_index

    @property
    def level_count(self) -> int:
        return len(self.floors)

    @property
    def levelCount(self) -> int:
        return len(self.floors)

    @property
    def _ground(self) -> int:
        if not self.floors:
            return 0
        return max(0, min(self.ground_index, len(self.floors) - 1))

    def _safe_floor_index(self, index: int) -> int:
        assert len(self.floors) > 0, "BuildingLevels must have at least one floor"
        if not self.floors:
            return 0
        max_index = len(self.floors) - 1
        if index < 0:
            return 0
        if index > max_index:
            return max_index
        return index

    def elevation_of(self, index: int) -> Length:
        """Elevation of the floor surface at index relative to the ground floor."""
        i = self._safe_floor_index(index)
        g = self._ground
        total = 0.0
        if i >= g:
            for k in range(g, i):
                total += self.floors[k].height.meters
        else:
            for k in range(i, g):
                total -= self.floors[k].height.meters
        return Length(total)

    elevationOf = elevation_of

    def floor_height_of(self, index: int) -> Length:
        """Floor-to-floor height of the level at index (clamped into range)."""
        return self.floors[self._safe_floor_index(index)].height

    floorHeightOf = floor_height_of

    def ceiling_elevation_of(
        self,
        index: int,
        mounting: MountingHeights = _DEFAULT_MOUNTING,
    ) -> Length:
        """Elevation of the horizontal distribution main on index."""
        i = self._safe_floor_index(index)
        return Length(
            self.elevation_of(i).meters
            + self.floors[i].height.meters
            - mounting.ceiling_drop.meters
        )

    ceilingElevationOf = ceiling_elevation_of

    def fixture_elevation_of(
        self,
        index: int,
        mounting: MountingHeights = _DEFAULT_MOUNTING,
    ) -> Length:
        """Elevation of a fixture connection on index: floor surface + fixtureHeight."""
        return Length(
            self.elevation_of(self._safe_floor_index(index)).meters
            + mounting.fixture_height.meters
        )

    fixtureElevationOf = fixture_elevation_of

    def riser_length(
        self,
        from_index: int | None = None,
        to_index: int | None = None,
        *,
        fromIndex: int | None = None,
        toIndex: int | None = None,
    ) -> Length:
        """Vertical run between two floor surfaces (always >= 0)."""
        fi = fromIndex if fromIndex is not None else from_index
        ti = toIndex if toIndex is not None else to_index
        if fi is None or ti is None:
            raise TypeError("riser_length() requires from_index and to_index")
        return Length(abs(self.elevation_of(ti).meters - self.elevation_of(fi).meters))

    riserLength = riser_length

    @property
    def total_height(self) -> Length:
        """Total building height (sum of all floor heights, basements included)."""
        return Length(sum(f.height.meters for f in self.floors))

    @property
    def totalHeight(self) -> Length:
        return self.total_height

    @property
    def roof_elevation(self) -> Length:
        """Roof elevation in the ground-relative frame."""
        if not self.floors:
            return Length(0.0)
        return Length(
            self.elevation_of(len(self.floors) - 1).meters + self.floors[-1].height.meters
        )

    @property
    def roofElevation(self) -> Length:
        return self.roof_elevation
