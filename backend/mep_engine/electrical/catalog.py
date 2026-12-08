"""Manufacturer parts catalogue — the commercial layer's part dataset.

Ported verbatim from packages/mechx_engine/lib/electrical/catalog.dart,
loading the 7 JSON brand datasets under catalog_data/*.json.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..standards.profile import _DartStrEnum


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _as_num(v: Any) -> float | None:
    return float(v) if _is_num(v) else None


class PartCategory(_DartStrEnum):
    """Coarse classification of a catalogue part."""
    breaker = "breaker"
    cable = "cable"
    rcd = "rcd"
    busbar = "busbar"
    enclosure = "enclosure"
    accessory = "accessory"


class VendorBrand(_DartStrEnum):
    """Embedded catalogue brands in registry order."""
    schneider = "Schneider"
    mitsubishi = "Mitsubishi Electric"
    ls = "LS Electric"
    abb = "ABB"
    legrand = "Legrand"
    chint = "Chint"
    generic = "Generic"


@dataclass(frozen=True, slots=True)
class Part:
    """A single orderable catalogue part."""
    sku: str
    manufacturer: str
    category: PartCategory
    series: str
    model: str
    attributes: dict[str, Any]
    unit: str = "ea"

    @property
    def rating_a(self) -> float | None:
        return _as_num(self.attributes.get("ratingA"))

    @property
    def ratingA(self) -> float | None:
        return self.rating_a

    @property
    def poles(self) -> int | None:
        v = _as_num(self.attributes.get("poles"))
        return int(v) if v is not None else None

    @property
    def curve(self) -> str | None:
        v = self.attributes.get("curve")
        return v if isinstance(v, str) else None

    @property
    def device_class(self) -> str | None:
        v = self.attributes.get("deviceClass")
        return v if isinstance(v, str) else None

    @property
    def deviceClass(self) -> str | None:
        return self.device_class

    @property
    def csa_mm2(self) -> float | None:
        return _as_num(self.attributes.get("csaMm2"))

    @property
    def csaMm2(self) -> float | None:
        return self.csa_mm2

    @property
    def cable_type(self) -> str | None:
        v = self.attributes.get("type")
        return v if isinstance(v, str) else None

    @property
    def cableType(self) -> str | None:
        return self.cable_type

    @property
    def cores(self) -> int | None:
        v = _as_num(self.attributes.get("cores"))
        return int(v) if v is not None else None

    @property
    def breaking_ka(self) -> float | None:
        return _as_num(self.attributes.get("breakingKa"))

    @property
    def breakingKa(self) -> float | None:
        return self.breaking_ka

    @property
    def residual_ma(self) -> float | None:
        return _as_num(self.attributes.get("residualMa"))

    @property
    def residualMa(self) -> float | None:
        return self.residual_ma

    @property
    def rcd_type(self) -> str | None:
        t = self.attributes.get("rcdType")
        if t is None:
            t = self.attributes.get("acClass")
        return t.strip().upper() if isinstance(t, str) else None

    @property
    def rcdType(self) -> str | None:
        return self.rcd_type

    @property
    def rcd_time_delayed(self) -> bool:
        if self.attributes.get("timeDelayed") is True:
            return True
        t = self.rcd_type
        return t is not None and (t.endswith("-S") or t.endswith(" S") or t == "S")

    @property
    def rcdTimeDelayed(self) -> bool:
        return self.rcd_time_delayed


# VERIFY each against manufacturer datasheet before ordering.
seed_catalog: list[Part] = [
    # Schneider Acti9 iC60N MCBs — 1-pole, C-curve, 6 kA Icn
    Part(sku="A9F44106", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 1P C6", attributes={"ratingA": 6, "poles": 1, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44110", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 1P C10", attributes={"ratingA": 10, "poles": 1, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44116", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 1P C16", attributes={"ratingA": 16, "poles": 1, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44120", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 1P C20", attributes={"ratingA": 20, "poles": 1, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44125", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 1P C25", attributes={"ratingA": 25, "poles": 1, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44132", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 1P C32", attributes={"ratingA": 32, "poles": 1, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44163", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 1P C63", attributes={"ratingA": 63, "poles": 1, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    # Schneider Acti9 iC60N MCBs — 3-pole, C-curve, 6 kA Icn
    Part(sku="A9F44316", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 3P C16", attributes={"ratingA": 16, "poles": 3, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44325", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 3P C25", attributes={"ratingA": 25, "poles": 3, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44332", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 3P C32", attributes={"ratingA": 32, "poles": 3, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    Part(sku="A9F44363", manufacturer="Schneider Electric", category=PartCategory.breaker, series="Acti9 iC60N", model="iC60N 3P C63", attributes={"ratingA": 63, "poles": 3, "curve": "C", "deviceClass": "MCB", "breakingKa": 6}),
    # Schneider ComPacT NSX TMD MCCBs — 3-pole, 36 kA Icu
    Part(sku="LV429630", manufacturer="Schneider Electric", category=PartCategory.breaker, series="ComPacT NSX100F", model="NSX100F TMD 100A 3P3d", attributes={"ratingA": 100, "poles": 3, "deviceClass": "MCCB", "tripUnit": "TMD", "breakingKa": 36}),
    Part(sku="LV430630", manufacturer="Schneider Electric", category=PartCategory.breaker, series="ComPacT NSX160F", model="NSX160F TMD 160A 3P3d", attributes={"ratingA": 160, "poles": 3, "deviceClass": "MCCB", "tripUnit": "TMD", "breakingKa": 36}),
    Part(sku="LV431630", manufacturer="Schneider Electric", category=PartCategory.breaker, series="ComPacT NSX250F", model="NSX250F TMD 250A 3P3d", attributes={"ratingA": 250, "poles": 3, "deviceClass": "MCCB", "tripUnit": "TMD", "breakingKa": 36}),
    # Generic SNI cables — NYY 0.6/1 kV copper ladder
    Part(sku="NYY-1.5", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 1.5 mm² Cu", unit="m", attributes={"csaMm2": 1.5, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-2.5", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 2.5 mm² Cu", unit="m", attributes={"csaMm2": 2.5, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-4", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 4 mm² Cu", unit="m", attributes={"csaMm2": 4, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-6", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 6 mm² Cu", unit="m", attributes={"csaMm2": 6, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-10", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 10 mm² Cu", unit="m", attributes={"csaMm2": 10, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-16", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 16 mm² Cu", unit="m", attributes={"csaMm2": 16, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-25", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 25 mm² Cu", unit="m", attributes={"csaMm2": 25, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-35", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 35 mm² Cu", unit="m", attributes={"csaMm2": 35, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    Part(sku="NYY-50", manufacturer="Generic", category=PartCategory.cable, series="NYY 0.6/1kV", model="NYY 50 mm² Cu", unit="m", attributes={"csaMm2": 50, "type": "NYY", "conductor": "Cu", "voltageRating": "0.6/1 kV"}),
    # Generic SNI cables — NYM 300/500 V sheathed indoor
    Part(sku="NYM-1.5", manufacturer="Generic", category=PartCategory.cable, series="NYM 300/500V", model="NYM 1.5 mm² Cu", unit="m", attributes={"csaMm2": 1.5, "type": "NYM", "conductor": "Cu", "voltageRating": "300/500 V"}),
    Part(sku="NYM-2.5", manufacturer="Generic", category=PartCategory.cable, series="NYM 300/500V", model="NYM 2.5 mm² Cu", unit="m", attributes={"csaMm2": 2.5, "type": "NYM", "conductor": "Cu", "voltageRating": "300/500 V"}),
]
seedCatalog = seed_catalog

_CATEGORY_MAP: dict[str, PartCategory] = {
    "breaker": PartCategory.breaker,
    "cable": PartCategory.cable,
    "busbar": PartCategory.busbar,
    "enclosure": PartCategory.enclosure,
}

known_part_categories: set[str] = {
    # power
    "breaker", "cable", "busbar", "enclosure", "accessory",
    # final-circuit points & switching
    "light_fixture", "switch", "smart_switch", "socket_outlet",
    # control
    "contactor", "overload_relay", "control_relay", "timer_relay",
    "phase_protection_relay", "pilot_device", "indicator_lamp",
    "control_transformer", "control_protection", "vfd", "soft_starter",
    "vfd_accessory", "aux_contact_block", "terminal_block",
    # metering
    "panel_meter", "current_transformer",
    # level / pump
    "level_relay", "float_switch", "electrode_assembly", "pressure_switch",
    "pressure_transmitter", "level_sensor", "alternator_relay", "hoa_selector",
    "run_hour_meter", "alarm_device",
}
knownPartCategories = known_part_categories

_CATALOG_DIR = Path(__file__).resolve().parent / "catalog_data"

# Registry of embedded brand datasets in PanelMaker CATALOG_SOURCES order.
_CATALOG_SOURCES: tuple[tuple[str, str], ...] = (
    ("Schneider", "schneider.json"),
    ("Mitsubishi Electric", "mitsubishi.json"),
    ("LS Electric", "ls.json"),
    ("ABB", "abb.json"),
    ("Legrand", "legrand.json"),
    ("Chint", "chint.json"),
    ("Generic", "cables.json"),
)


@dataclass(frozen=True, slots=True)
class CatalogIssue:
    """A catalogue row that failed validation, with the reason."""
    brand: str
    index: int
    sku: str
    reason: str

    def __str__(self) -> str:
        return f'[{self.brand} #{self.index} "{self.sku}"] {self.reason}'


def _is_positive_num(v: Any) -> bool:
    return _is_num(v) and float(v) > 0.0


def _load_brand(
    brand: str,
    json_filename: str,
    seen: set[str],
    issues: list[CatalogIssue],
) -> list[Part]:
    parts: list[Part] = []
    json_path = _CATALOG_DIR / json_filename
    try:
        decoded = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception:
        issues.append(CatalogIssue(brand=brand, index=-1, sku="", reason="malformed catalogue file"))
        return parts

    if not isinstance(decoded, Mapping) or not isinstance(decoded.get("parts"), list):
        issues.append(CatalogIssue(brand=brand, index=-1, sku="", reason="malformed catalogue file"))
        return parts

    rows = decoded["parts"]
    for index, raw in enumerate(rows):
        def fail(reason: str, _idx: int = index, _raw: Any = raw) -> None:
            sku_str = _raw["sku"] if isinstance(_raw, Mapping) and isinstance(_raw.get("sku"), str) else "?"
            issues.append(CatalogIssue(brand=brand, index=_idx, sku=sku_str, reason=reason))

        if not isinstance(raw, Mapping):
            fail("row not an object")
            continue
        sku = raw.get("sku")
        if not isinstance(sku, str) or not sku.strip():
            fail("missing sku")
            continue
        if sku in seen:
            fail(f'duplicate sku "{sku}"')
            continue
        cat_str = raw.get("category")
        if not isinstance(cat_str, str) or cat_str not in known_part_categories:
            fail(f'unknown category "{cat_str}"')
            continue
        model = raw.get("model")
        if not isinstance(model, str) or not model.strip():
            fail("missing model")
            continue
        attrs_raw = raw.get("attributes")
        if not isinstance(attrs_raw, Mapping):
            fail("attributes not an object")
            continue
        a = dict(attrs_raw)
        if "ratingA" in a and not _is_positive_num(a["ratingA"]):
            fail("ratingA must be a positive number")
            continue
        if "poles" in a and (isinstance(a["poles"], bool) or a["poles"] not in (1, 2, 3, 4)):
            fail(f"poles must be 1-4 (got {a['poles']})")
            continue
        if "curve" in a and a["curve"] not in ("B", "C", "D"):
            fail(f"curve must be B/C/D (got {a['curve']})")
            continue
        if "breakingKa" in a and not _is_positive_num(a["breakingKa"]):
            fail("breakingKa must be a positive number")
            continue

        seen.add(sku)
        series = raw["series"] if isinstance(raw.get("series"), str) else model
        unit = raw["unit"] if isinstance(raw.get("unit"), str) else "ea"
        manufacturer = raw["manufacturer"] if isinstance(raw.get("manufacturer"), str) else brand
        parts.append(
            Part(
                sku=sku,
                manufacturer=manufacturer,
                category=_CATEGORY_MAP.get(cat_str, PartCategory.accessory),
                series=series,
                model=model,
                unit=unit,
                attributes={**a, "partCategory": cat_str},
            )
        )
    return parts


_cached_catalog: tuple[tuple[Part, ...], tuple[CatalogIssue, ...]] | None = None


def _load_all() -> tuple[tuple[Part, ...], tuple[CatalogIssue, ...]]:
    global _cached_catalog
    if _cached_catalog is not None:
        return _cached_catalog
    seen: set[str] = set()
    issues: list[CatalogIssue] = []
    parts: list[Part] = []
    for brand, filename in _CATALOG_SOURCES:
        parts.extend(_load_brand(brand, filename, seen, issues))
    _cached_catalog = (tuple(parts), tuple(issues))
    return _cached_catalog


def _build_catalog_brands() -> list[str]:
    out: list[str] = []
    for brand, _ in _CATALOG_SOURCES:
        if brand not in out:
            out.append(brand)
    return out


catalog_brands: list[str] = _build_catalog_brands()
catalogBrands: list[str] = catalog_brands


def full_catalog() -> list[Part]:
    """Every validated catalogue Part across ALL embedded brands, de-duplicated by SKU."""
    return list(_load_all()[0])


fullCatalog = full_catalog


def get_catalog_issues() -> list[CatalogIssue]:
    return list(_load_all()[1])


# Eagerly expose catalog_issues / catalogIssues list matching Dart getter `catalogIssues`.
catalog_issues: list[CatalogIssue] = get_catalog_issues()
catalogIssues: list[CatalogIssue] = catalog_issues


def parts_for_brand(parts: Sequence[Part], brand: str | None) -> list[Part]:
    """Narrow a parts list to a single manufacturer while keeping Generic cables."""
    if brand is None:
        return list(parts)
    brand_str = str(brand.value if isinstance(brand, VendorBrand) else brand)
    if not brand_str:
        return list(parts)
    return [p for p in parts if p.manufacturer == brand_str or p.manufacturer == "Generic"]


partsForBrand = parts_for_brand
