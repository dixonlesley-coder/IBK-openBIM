"""Occupancy-keyed diversity / demand-factor library for the electrical domain.

Ported verbatim from packages/mechx_engine/lib/electrical/diversity_library.dart.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from ..standards.profile import StandardValue, VerificationStatus
from .load_kind import LoadKind


class DiversityLibrary(ABC):
    """Pluggable demand-factor library interface — occupancy + load kind -> demand factor in 0..1."""

    @property
    @abstractmethod
    def interface_version(self) -> int:
        ...

    @property
    def interfaceVersion(self) -> int:
        return self.interface_version

    @property
    @abstractmethod
    def occupancy_ids(self) -> list[str]:
        ...

    @property
    def occupancyIds(self) -> list[str]:
        return self.occupancy_ids

    @abstractmethod
    def occupancy_label(self, occupancy_id: str) -> str:
        ...

    def occupancyLabel(self, occupancy_id: str) -> str:
        return self.occupancy_label(occupancy_id)

    @abstractmethod
    def has_occupancy(self, occupancy_id: str) -> bool:
        ...

    def hasOccupancy(self, occupancy_id: str) -> bool:
        return self.has_occupancy(occupancy_id)

    @abstractmethod
    def demand_factor_for(
        self,
        occupancy_id: str,
        load_kind: LoadKind,
        *,
        fallback: float,
    ) -> float:
        ...

    def demandFactorFor(
        self,
        occupancy_id: str,
        load_kind: LoadKind,
        *,
        fallback: float,
    ) -> float:
        return self.demand_factor_for(occupancy_id, load_kind, fallback=fallback)


@dataclass(frozen=True, slots=True)
class PuilDiversityLibrary(DiversityLibrary):
    """PUIL/IEC-flavoured concrete diversity library, seeded from general LV demand-factor practice."""

    _LABELS: dict[str, str] = None  # type: ignore[assignment]
    _TABLE: dict[str, dict[LoadKind, float]] = None  # type: ignore[assignment]

    @property
    def interface_version(self) -> int:
        return 1

    @property
    def occupancy_ids(self) -> list[str]:
        return list(_PUIL_LABELS.keys())

    def occupancy_label(self, occupancy_id: str) -> str:
        return _PUIL_LABELS.get(occupancy_id, occupancy_id)

    def has_occupancy(self, occupancy_id: str) -> bool:
        return occupancy_id in _PUIL_TABLE

    def demand_factor_for(
        self,
        occupancy_id: str,
        load_kind: LoadKind,
        *,
        fallback: float,
    ) -> float:
        by_kind = _PUIL_TABLE.get(occupancy_id)
        if by_kind is None:
            return float(fallback)
        f = by_kind.get(LoadKind(load_kind))
        if f is None:
            return float(fallback)
        if f < 0.0:
            return 0.0
        if f > 1.0:
            return 1.0
        return float(f)


_PUIL_LABELS: dict[str, str] = {
    "residential": "Residential / dwelling",
    "office": "Office / commercial",
    "retail": "Retail / shop",
    "hospital": "Hospital / healthcare",
    "hotel": "Hotel / hospitality",
    "industrial": "Industrial / workshop",
}

_PUIL_TABLE: dict[str, dict[LoadKind, float]] = {
    "residential": {
        LoadKind.general: 0.6,
        LoadKind.lighting: 0.66,
        LoadKind.socket: 0.5,
        LoadKind.heating: 0.8,
        LoadKind.hvac: 0.75,
        LoadKind.motor: 0.7,
        LoadKind.pump: 0.7,
        LoadKind.evCharger: 0.6,
    },
    "office": {
        LoadKind.general: 0.7,
        LoadKind.lighting: 0.9,
        LoadKind.socket: 0.4,
        LoadKind.heating: 0.8,
        LoadKind.hvac: 0.9,
        LoadKind.motor: 0.75,
        LoadKind.pump: 0.75,
        LoadKind.evCharger: 0.7,
    },
    "retail": {
        LoadKind.general: 0.8,
        LoadKind.lighting: 0.9,
        LoadKind.socket: 0.5,
        LoadKind.heating: 0.85,
        LoadKind.hvac: 0.9,
        LoadKind.motor: 0.8,
        LoadKind.pump: 0.8,
        LoadKind.evCharger: 0.7,
    },
    "hospital": {
        LoadKind.general: 0.8,
        LoadKind.lighting: 0.9,
        LoadKind.socket: 0.6,
        LoadKind.heating: 0.9,
        LoadKind.hvac: 0.95,
        LoadKind.motor: 0.85,
        LoadKind.pump: 0.85,
        LoadKind.evCharger: 0.7,
    },
    "hotel": {
        LoadKind.general: 0.6,
        LoadKind.lighting: 0.8,
        LoadKind.socket: 0.4,
        LoadKind.heating: 0.8,
        LoadKind.hvac: 0.85,
        LoadKind.motor: 0.75,
        LoadKind.pump: 0.75,
        LoadKind.evCharger: 0.6,
    },
    "industrial": {
        LoadKind.general: 0.8,
        LoadKind.lighting: 0.9,
        LoadKind.socket: 0.5,
        LoadKind.heating: 0.9,
        LoadKind.hvac: 0.85,
        LoadKind.motor: 0.85,
        LoadKind.pump: 0.85,
        LoadKind.evCharger: 0.8,
    },
}

diversity_library_verify_items: list[str] = [
    "occupancy demand-factor library (residential / office / retail / hospital / "
    "hotel / industrial × lighting / socket / HVAC / motor / pump …)"
]
diversityLibraryVerifyItems = diversity_library_verify_items

diversity_library_standard_value: StandardValue[Any] = StandardValue(
    "occupancy diversity / demand-factor library",
    unit="table",
    citation=(
        "IEC 60364-1 Annex / NEC Art. 220 demand-factor practice — engineering "
        "estimate (not a PUIL clause)"
    ),
    verified=False,
    status=VerificationStatus.secondarySource,
    note=(
        "Per-occupancy, per-load-kind demand (utilisation) factors are general "
        "LV engineering norms, NOT a verbatim PUIL 2011 / SNI 0225:2011 table. "
        "Verify the diversity assumptions against the official PUIL clause and "
        "the project brief before a submission."
    ),
)
diversityLibraryStandardValue = diversity_library_standard_value
