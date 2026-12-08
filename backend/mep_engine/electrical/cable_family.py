"""Cable-family construction facts for Indonesian LV cable families (NYY / NYM / NYA / NYAF / FRC / BC).

Ported verbatim from packages/mechx_engine/lib/electrical/cable_family.dart
(+ kDrawingCableFamilyDescriptions from lib/report/drawing_strings_electrical.dart).
"""
from __future__ import annotations

from ..standards.profile import _DartStrEnum
from ..standards.puil import ConductorInsulation
from .load_kind import LoadKind


class CableType(_DartStrEnum):
    """Standard Indonesian LV cable / conductor families."""
    NYY = "NYY"
    NYM = "NYM"
    NYA = "NYA"
    NYAF = "NYAF"
    FRC = "FRC"
    BC = "BC"


# VERIFY — secondarySource (standard Indonesian cable constructions: Supreme/SUCACO + SNI/IEC).
cable_family_insulation: dict[str, ConductorInsulation] = {
    "NYY": ConductorInsulation.pvc,
    "NYM": ConductorInsulation.pvc,
    "NYA": ConductorInsulation.pvc,
    "NYAF": ConductorInsulation.pvc,
    "FRC": ConductorInsulation.xlpe,
}
cableFamilyInsulation = cable_family_insulation

k_drawing_cable_family_descriptions: dict[str, tuple[str, str]] = {
    "NYY": (
        "Kabel daya, PVC 0.6/1 kV (feeder / sub-main)",
        "Power cable, PVC 0.6/1 kV (feeders / sub-mains)",
    ),
    "NYM": (
        "Kabel berselubung, PVC 300/500 V (sirkuit akhir)",
        "Sheathed cable, PVC 300/500 V (final circuits)",
    ),
    "NYA": (
        "Inti tunggal, PVC 450/750 V (dalam conduit)",
        "Single-core, PVC 450/750 V (in conduit)",
    ),
    "NYAF": (
        "Inti tunggal fleksibel, PVC (pengawatan panel)",
        "Flexible single-core, PVC (panel wiring)",
    ),
    "FRC": (
        "Kabel tahan api, kelas 90 C (keselamatan jiwa)",
        "Fire-resistant cable, 90 C class (life-safety)",
    ),
    "BC": (
        "Penghantar tembaga telanjang (pembumian)",
        "Bare copper conductor (earthing)",
    ),
}
kDrawingCableFamilyDescriptions = k_drawing_cable_family_descriptions


def drawing_cable_family_description(family: str) -> tuple[str, str]:
    """Return (Indonesian, English) description of cable family."""
    key = str(family.value if isinstance(family, CableType) else family)
    return k_drawing_cable_family_descriptions.get(
        key,
        (f"Konstruksi kabel ({key})", f"Cable construction ({key})"),
    )


drawingCableFamilyDescription = drawing_cable_family_description


def insulation_for_cable_type(
    cable_type: str | None = None,
    *,
    fallback: ConductorInsulation,
    cableType: str | None = None,
) -> ConductorInsulation:
    """Resolve conductor insulation temperature-class for cable_type, or fallback."""
    ct = cableType if cableType is not None else cable_type
    if ct is None:
        return fallback
    key = str(ct.value if isinstance(ct, CableType) else ct)
    return cable_family_insulation.get(key, fallback)


insulationForCableType = insulation_for_cable_type


def default_cable_family(kind: LoadKind | None) -> str:
    """Conventional cable family for a circuit without explicit cableType.

    VERIFY — drawing convention, not a PUIL clause.
    """
    if kind in (
        LoadKind.lighting,
        LoadKind.socket,
        LoadKind.general,
        LoadKind.heating,
    ):
        return "NYM"
    return "NYY"


defaultCableFamily = default_cable_family


def cable_family_description(family: str) -> str:
    """English construction description per cable family (from kDrawingCableFamilyDescriptions)."""
    return drawing_cable_family_description(family)[1]


cableFamilyDescription = cable_family_description
