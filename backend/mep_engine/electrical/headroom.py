"""Spare-ways / future-load HEADROOM for a distribution panel.

Ported verbatim from packages/mechx_engine/lib/electrical/headroom.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, Mapping


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


@dataclass(frozen=True, init=False, slots=True)
class HeadroomSpec:
    """A panel's spare-ways / future-load headroom."""
    spare_percentage: float
    spare_ways: int

    none: ClassVar[HeadroomSpec]

    def __init__(
        self,
        spare_percentage: float | None = None,
        spare_ways: int | None = None,
        *,
        sparePercentage: float | None = None,
        spareWays: int | None = None,
    ) -> None:
        sp = sparePercentage if sparePercentage is not None else (
            spare_percentage if spare_percentage is not None else 0.0
        )
        sw = spareWays if spareWays is not None else (
            spare_ways if spare_ways is not None else 0
        )
        object.__setattr__(self, "spare_percentage", float(sp))
        object.__setattr__(self, "spare_ways", int(sw))

    @property
    def sparePercentage(self) -> float:
        return self.spare_percentage

    @property
    def spareWays(self) -> int:
        return self.spare_ways

    @property
    def demand_multiplier(self) -> float:
        pct = self.spare_percentage if self.spare_percentage > 0.0 else 0.0
        return 1.0 + pct / 100.0

    @property
    def demandMultiplier(self) -> float:
        return self.demand_multiplier

    @property
    def effective_spare_ways(self) -> int:
        return self.spare_ways if self.spare_ways > 0 else 0

    @property
    def effectiveSpareWays(self) -> int:
        return self.effective_spare_ways

    @property
    def is_active(self) -> bool:
        return self.demand_multiplier > 1.0 or self.effective_spare_ways > 0

    @property
    def isActive(self) -> bool:
        return self.is_active

    def copy_with(
        self,
        *,
        spare_percentage: float | None = None,
        spare_ways: int | None = None,
        sparePercentage: float | None = None,
        spareWays: int | None = None,
    ) -> HeadroomSpec:
        sp = sparePercentage if sparePercentage is not None else spare_percentage
        sw = spareWays if spareWays is not None else spare_ways
        return HeadroomSpec(
            spare_percentage=self.spare_percentage if sp is None else sp,
            spare_ways=self.spare_ways if sw is None else sw,
        )

    copyWith = copy_with

    def to_json(self) -> dict[str, Any]:
        return {
            "sparePercentage": self.spare_percentage,
            "spareWays": self.spare_ways,
        }

    toJson = to_json

    @staticmethod
    def from_json(json_map: Mapping[str, Any]) -> HeadroomSpec:
        raw_sp = json_map.get("sparePercentage")
        raw_sw = json_map.get("spareWays")
        return HeadroomSpec(
            spare_percentage=float(raw_sp) if _is_num(raw_sp) else 0.0,
            spare_ways=int(raw_sw) if _is_num(raw_sw) else 0,
        )

    fromJson = from_json


HeadroomSpec.none = HeadroomSpec()
