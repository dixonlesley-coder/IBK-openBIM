"""Air-side ventilation standards — pluggable data for ACH-driven sizing.

Ported verbatim from packages/mechx_engine/lib/standards/ventilation.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from .profile import StandardValue, VentilationStandardsProfile, VerificationStatus, _DartStrEnum


class GrilleApplication(_DartStrEnum):
    """Occupancy / application categories for grille face-velocity limits."""
    bedroom = "bedroom"
    livingSpace = "livingSpace"
    office = "office"
    retail = "retail"
    industrial = "industrial"


class RoomType(_DartStrEnum):
    """Room / space types with a characteristic ventilation air-change rate."""
    corridor = "corridor"
    lobby = "lobby"
    office = "office"
    bedroom = "bedroom"
    livingRoom = "livingRoom"
    classroom = "classroom"
    meetingRoom = "meetingRoom"
    retail = "retail"
    restaurant = "restaurant"
    toilet = "toilet"
    hospitalWard = "hospitalWard"
    laboratory = "laboratory"
    serverRoom = "serverRoom"
    commercialKitchen = "commercialKitchen"


def is_extract_room_type(type: RoomType) -> bool:  # noqa: A002
    """True when type is an extract-only space (toilet or commercialKitchen)."""
    rt = RoomType(type)
    return rt is RoomType.toilet or rt is RoomType.commercialKitchen


isExtractRoomType = is_extract_room_type


_ROOM_TYPE_LABELS: dict[RoomType, str] = {
    RoomType.corridor: "Corridor",
    RoomType.lobby: "Lobby",
    RoomType.office: "Office",
    RoomType.bedroom: "Bedroom",
    RoomType.livingRoom: "Living room",
    RoomType.classroom: "Classroom",
    RoomType.meetingRoom: "Meeting room",
    RoomType.retail: "Retail",
    RoomType.restaurant: "Restaurant",
    RoomType.toilet: "Toilet",
    RoomType.hospitalWard: "Hospital ward",
    RoomType.laboratory: "Laboratory",
    RoomType.serverRoom: "Server room",
    RoomType.commercialKitchen: "Commercial kitchen",
}


def room_type_label(type: RoomType) -> str:  # noqa: A002
    """Human-readable label for RoomType."""
    return _ROOM_TYPE_LABELS[RoomType(type)]


roomTypeLabel = room_type_label


_ACH_VALUES: dict[RoomType, float] = {
    # SNI 03-6572-2001 Tabel 4.4.1
    RoomType.corridor: 4.0,
    RoomType.lobby: 4.0,
    RoomType.office: 6.0,
    RoomType.classroom: 8.0,
    RoomType.retail: 6.0,
    RoomType.restaurant: 6.0,
    RoomType.toilet: 10.0,
    RoomType.commercialKitchen: 20.0,
    # Not in Tabel 4.4.1 — general HVAC practice (notAnSniClause)
    RoomType.bedroom: 5.0,
    RoomType.livingRoom: 6.0,
    RoomType.meetingRoom: 8.0,
    RoomType.hospitalWard: 6.0,
    RoomType.laboratory: 10.0,
    RoomType.serverRoom: 15.0,
}

_SNI_TABLE_ROOMS: frozenset[RoomType] = frozenset({
    RoomType.corridor,
    RoomType.lobby,
    RoomType.office,
    RoomType.classroom,
    RoomType.retail,
    RoomType.restaurant,
    RoomType.toilet,
    RoomType.commercialKitchen,
})

_COOLING_DENSITY: dict[RoomType, float] = {
    RoomType.corridor: 400.0,
    RoomType.lobby: 500.0,
    RoomType.office: 600.0,
    RoomType.bedroom: 500.0,
    RoomType.livingRoom: 500.0,
    RoomType.classroom: 600.0,
    RoomType.meetingRoom: 700.0,
    RoomType.retail: 600.0,
    RoomType.restaurant: 700.0,
    RoomType.toilet: 450.0,
    RoomType.hospitalWard: 550.0,
    RoomType.laboratory: 700.0,
    RoomType.serverRoom: 1000.0,
    RoomType.commercialKitchen: 900.0,
}


@dataclass(frozen=True, slots=True)
class SniVentilationProfile(VentilationStandardsProfile):
    """SNI-context ventilation profile (SNI 03-6572-2001 + general HVAC practice)."""

    _DOC = "SNI 03-6572-2001"
    _SOURCE_URL = "https://jshee.ppns.ac.id/index.php/JSHEE/article/download/14/18/100"

    @property
    def name(self) -> str:
        return "SNI (ventilation / ACH)"

    @property
    def revision(self) -> str:
        return (
            "ACH values are general HVAC practice (ASHRAE 62.1 / CIBSE Guide B) "
            "cross-checked against SNI 03-6572-2001. Tabel 4.4.1 spaces are "
            "sniVerbatim; spaces outside the table (and the area-density cooling "
            "rule) are notAnSniClause — confirmed general practice, not pending "
            "debt (2026-07 research pass)."
        )

    def recommended_ach(self, type: RoomType) -> StandardValue[float]:  # noqa: A002
        rt = RoomType(type)
        ach = _ACH_VALUES[rt]
        from_table = rt in _SNI_TABLE_ROOMS
        label = room_type_label(rt)
        return StandardValue(
            ach,
            unit="ACH (1/h)",
            citation=(
                f"{self._DOC} Tabel 4.4.1 — kebutuhan ventilasi mekanis ({label})"
                if from_table
                else (
                    "general HVAC practice (ASHRAE 62.1-class) — laju perubahan udara "
                    f"({label}); not governed by any {self._DOC} clause"
                )
            ),
            source_url=self._SOURCE_URL,
            verified=from_table,
            status=(
                VerificationStatus.sniVerbatim
                if from_table
                else VerificationStatus.notAnSniClause
            ),
            note=(
                f"{label}: {ach:.0f} air changes per hour, per SNI 03-6572-2001 "
                "Tabel 4.4.1 (kebutuhan ventilasi mekanis)."
                if from_table
                else (
                    f"{label}: {ach:.0f} air changes per hour. Confirmed NOT in "
                    "SNI 03-6572-2001 Tabel 4.4.1 (the table enumerates "
                    "office/restaurant/retail/workshop/classroom/lobby/toilet/kitchen "
                    "only, per docs/standards-references.md); figure is general HVAC "
                    "practice (ASHRAE 62.1-class), deliberately not an SNI clause."
                )
            ),
        )

    def cooling_load_density_btu_per_hr_m2(self, type: RoomType) -> StandardValue[float]:  # noqa: A002
        rt = RoomType(type)
        d = _COOLING_DENSITY[rt]
        label = room_type_label(rt)
        return StandardValue(
            d,
            unit="BTU/h per m2",
            citation=(
                "general HVAC / AC-installer practice — beban pendinginan per "
                f"luas ({label}); not governed by any {self._DOC} clause"
            ),
            source_url=self._SOURCE_URL,
            status=VerificationStatus.notAnSniClause,
            note=(
                f"{label}: {d:.0f} BTU/h per m2 floor. "
                "Corroborated against the common Indonesian rule of ~600 (well "
                "insulated) to ~800 (sun-exposed / poorly insulated) BTU/h per m2; "
                "low-gain spaces ~400-500, equipment-heavy ~900-1000. Confirmed: "
                "SNI 03-6572-2001 is ACH/fresh-air based and prescribes no "
                "area-density (BTU/h per m2) cooling figure — this is deliberately "
                "general practice, not an SNI clause."
            ),
        )

    def grille_application_for(self, type: RoomType) -> GrilleApplication:  # noqa: A002
        rt = RoomType(type)
        if rt in (RoomType.bedroom, RoomType.hospitalWard):
            return GrilleApplication.bedroom
        if rt in (RoomType.livingRoom, RoomType.classroom, RoomType.meetingRoom):
            return GrilleApplication.livingSpace
        if rt in (RoomType.office, RoomType.lobby, RoomType.corridor, RoomType.laboratory):
            return GrilleApplication.office
        if rt in (RoomType.retail, RoomType.restaurant, RoomType.toilet):
            return GrilleApplication.retail
        if rt in (RoomType.serverRoom, RoomType.commercialKitchen):
            return GrilleApplication.industrial
        raise ValueError(f"Unknown RoomType: {type!r}")

    @property
    def verify_checklist(self) -> list[StandardValue[Any]]:
        return [
            StandardValue(
                "air-change-rate (spaces not in SNI Tabel 4.4.1)",
                unit="ACH (1/h)",
                citation=(
                    "general HVAC practice (ASHRAE 62.1-class) — laju "
                    f"perubahan udara untuk ruang di luar {self._DOC} Tabel 4.4.1"
                ),
                source_url=self._SOURCE_URL,
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "ACH for spaces NOT listed in SNI 03-6572-2001 Tabel 4.4.1 "
                    "(bedroom, living room, meeting room, hospital ward, laboratory, "
                    "server room) is general HVAC practice; confirmed these spaces "
                    "are outside the table's scope (2026-07 research pass), so this "
                    "is deliberate general practice, not pending SNI confirmation. "
                    "The Tabel 4.4.1 spaces are separately verified."
                ),
            ),
            StandardValue(
                "cooling-load density (BTU/h per m², per room type)",
                unit="BTU/h per m2",
                citation=(
                    "general HVAC / AC-installer practice — beban pendinginan "
                    f"per luas; not governed by any {self._DOC} clause"
                ),
                source_url=self._SOURCE_URL,
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "Area-density AC sizing figures from general HVAC practice. "
                    "Confirmed (2026-07 research pass): SNI 03-6572-2001 is "
                    "ACH/fresh-air based and prescribes no area-density cooling "
                    "figure — no Indonesian SNI governs this rule of thumb."
                ),
            ),
            StandardValue(
                "extract-only air path for toilet / commercial kitchen",
                unit="rule",
                citation=(
                    "general HVAC practice — udara toilet / dapur dibuang, "
                    f"tidak disirkulasi ulang; {self._DOC} gives the rate, not the path"
                ),
                source_url=self._SOURCE_URL,
                verified=False,
                status=VerificationStatus.notAnSniClause,
                note=(
                    "A toilet or commercial-kitchen room is sized and "
                    "auto-placed as EXHAUST grilles on the exhaust service with a "
                    "plain exhaust fan — never as conditioned supply nor as return "
                    "air to an AHU/FCU. The ACH rate itself is the Tabel 4.4.1 "
                    "figure; the no-recirculation air path is general practice."
                ),
            ),
        ]


# Unify GrilleApplication with mep_engine.sizing.grille_sizing when present,
# placed at the bottom so circular imports never fail regardless of import order.
try:
    from ..sizing.grille_sizing import GrilleApplication as _SizingGrilleApplication
    GrilleApplication = _SizingGrilleApplication  # type: ignore[misc]
except ImportError:
    pass
