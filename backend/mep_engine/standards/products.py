"""MEP pipe products, duct products, and custom fixture catalog.

Ported verbatim from:
  - packages/mechx_engine/lib/standards/pipe_products.dart
  - packages/mechx_engine/lib/standards/duct_products.dart
  - packages/mechx_engine/lib/standards/custom_fixture.dart
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
import math
from typing import Any

from ..units import Length, Pressure, Roughness
from .profile import StandardValue, VerificationStatus, _DartStrEnum

# ===========================================================================
# 1. Pipe Products (ported from standards/pipe_products.dart)
# ===========================================================================


class PipeRegime(_DartStrEnum):
    """Hydraulic regime suitability hint for a pipe product."""
    pressurized = "pressurized"
    gravity = "gravity"
    both = "both"


class PipeProduct(_DartStrEnum):
    """A pipe product an engineer specifies per segment."""
    pprPn10 = "pprPn10"
    pprPn16 = "pprPn16"
    pprPn20 = "pprPn20"
    pvcAw = "pvcAw"
    pvcD = "pvcD"
    pvcJis = "pvcJis"
    castIron = "castIron"
    acousticPvc = "acousticPvc"
    hdpe = "hdpe"


@dataclass(frozen=True, init=False, slots=True)
class PipeProductSpec:
    """Per-product engineering data (the catalog row)."""
    label: str
    hazen_williams_c: float
    roughness: Roughness
    pressure_rating: Pressure | None
    regime: PipeRegime
    note: str
    status: VerificationStatus

    def __init__(
        self,
        *,
        label: str,
        hazen_williams_c: float | None = None,
        hazenWilliamsC: float | None = None,
        roughness: Roughness,
        pressure_rating: Pressure | None = None,
        pressureRating: Pressure | None = None,
        regime: PipeRegime,
        note: str,
        status: VerificationStatus = VerificationStatus.secondarySource,
    ) -> None:
        hwc = hazenWilliamsC if hazenWilliamsC is not None else hazen_williams_c
        if hwc is None:
            raise TypeError("PipeProductSpec requires hazen_williams_c")
        pr = pressureRating if pressureRating is not None else pressure_rating
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "hazen_williams_c", float(hwc))
        object.__setattr__(self, "roughness", roughness)
        object.__setattr__(self, "pressure_rating", pr)
        object.__setattr__(self, "regime", PipeRegime(regime))
        object.__setattr__(self, "note", note)
        object.__setattr__(self, "status", VerificationStatus(status))

    @property
    def hazenWilliamsC(self) -> float:
        return self.hazen_williams_c

    @property
    def pressureRating(self) -> Pressure | None:
        return self.pressure_rating


_EPS_SMOOTH_PLASTIC = Roughness(1.5e-6)  # 0.0015 mm
_EPS_CAST_IRON = Roughness(2.5e-4)  # 0.25 mm

PIPE_PRODUCT_SPECS: dict[PipeProduct, PipeProductSpec] = {
    PipeProduct.pprPn10: PipeProductSpec(
        label="PPR PN10",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=Pressure(1.0e6),
        regime=PipeRegime.pressurized,
        note=(
            "PPR-R PN10 (≤10 bar) low-pressure hot/cold supply. HW-C≈150, "
            "ε≈0.0015 mm (smooth plastic). VERIFY PN/temperature derating against "
            "the PPR catalogue (PN drops with sustained hot-water temperature)."
        ),
    ),
    PipeProduct.pprPn16: PipeProductSpec(
        label="PPR PN16",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=Pressure(1.6e6),
        regime=PipeRegime.pressurized,
        note=(
            "PPR-R PN16 (≤16 bar) common building-supply grade. HW-C≈150, "
            "ε≈0.0015 mm. VERIFY against PPR catalogue."
        ),
    ),
    PipeProduct.pprPn20: PipeProductSpec(
        label="PPR PN20",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=Pressure(2.0e6),
        regime=PipeRegime.pressurized,
        note=(
            "PPR-R PN20 (≤20 bar) risers / high-pressure hot supply. HW-C≈150, "
            "ε≈0.0015 mm. VERIFY against PPR catalogue."
        ),
    ),
    PipeProduct.pvcAw: PipeProductSpec(
        label="PVC AW (pressure)",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=Pressure(980665.0),
        regime=PipeRegime.pressurized,
        note=(
            "PVC class AW — Indonesian pressure-rated PVC (≈10 kgf/cm² ≈ 9.8 bar) "
            "cold-water supply workhorse. HW-C≈150, ε≈0.0015 mm. VERIFY the AW "
            "pressure class against SNI 06-0084 / the PVC catalogue."
        ),
    ),
    PipeProduct.pvcD: PipeProductSpec(
        label="PVC D (drainage)",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=None,
        regime=PipeRegime.gravity,
        note=(
            "PVC class D — thin-wall drainage/soil grade (≈5 kgf/cm² class, sized "
            "as gravity, not pressure). HW-C≈150, ε≈0.0015 mm. No working PN "
            "assigned (drainage). VERIFY the D class against SNI 06-0084."
        ),
    ),
    PipeProduct.pvcJis: PipeProductSpec(
        label="PVC JIS K-6741",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=None,
        regime=PipeRegime.gravity,
        note=(
            "PVC to JIS K-6741 — general drainage / low-pressure grade, thinner "
            "than AW. HW-C≈150, ε≈0.0015 mm. No working PN assigned. VERIFY "
            "against JIS K-6741."
        ),
    ),
    PipeProduct.castIron: PipeProductSpec(
        label="Cast iron (SML)",
        hazen_williams_c=110.0,
        roughness=_EPS_CAST_IRON,
        pressure_rating=None,
        regime=PipeRegime.gravity,
        note=(
            "Cast iron SML / hubless soil & waste. HW-C≈110 (aged uncoated; new "
            "lined can reach ~130), ε≈0.25 mm (Crane TP-410 cast-iron band). "
            "Gravity soil stack — no PN. VERIFY C against the lining condition."
        ),
    ),
    PipeProduct.acousticPvc: PipeProductSpec(
        label="Acoustic PVC",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=None,
        regime=PipeRegime.gravity,
        note=(
            "Acoustic (silencer) PVC — mineral-filled low-noise drainage; "
            "hydraulically the same as PVC drainage (smooth bore). HW-C≈150, "
            "ε≈0.0015 mm. Specified for noise, not pressure (no PN). VERIFY."
        ),
    ),
    PipeProduct.hdpe: PipeProductSpec(
        label="HDPE (PE100)",
        hazen_williams_c=150.0,
        roughness=_EPS_SMOOTH_PLASTIC,
        pressure_rating=Pressure(1.0e6),
        regime=PipeRegime.both,
        note=(
            "HDPE PE100 buried mains / pressure. Very smooth (HW-C≈150, "
            "ε≈0.0015 mm). PN depends on SDR: SDR17≈PN10 (default here), "
            "SDR11≈PN16. VERIFY PN against the chosen SDR."
        ),
    ),
}
pipe_product_specs = PIPE_PRODUCT_SPECS
pipeProductSpecs = PIPE_PRODUCT_SPECS


def hazen_williams_c_for(product: PipeProduct) -> float:
    return PIPE_PRODUCT_SPECS[PipeProduct(product)].hazen_williams_c


hazenWilliamsCFor = hazen_williams_c_for


def roughness_for(product: PipeProduct) -> Roughness:
    return PIPE_PRODUCT_SPECS[PipeProduct(product)].roughness


roughnessFor = roughness_for


def pressure_rating_for(product: PipeProduct) -> Pressure | None:
    return PIPE_PRODUCT_SPECS[PipeProduct(product)].pressure_rating


pressureRatingFor = pressure_rating_for


def regime_for(product: PipeProduct) -> PipeRegime:
    return PIPE_PRODUCT_SPECS[PipeProduct(product)].regime


regimeFor = regime_for


def label_for(product: PipeProduct) -> str:
    return PIPE_PRODUCT_SPECS[PipeProduct(product)].label


labelFor = label_for

NPS_INCHES: list[float] = [
    0.5,
    0.75,
    1.0,
    1.25,
    1.5,
    2.0,
    2.5,
    3.0,
    4.0,
    5.0,
    6.0,
    8.0,
    10.0,
    12.0,
]
nps_inches = NPS_INCHES
npsInches = NPS_INCHES

_NPS_TO_DN_MM: dict[float, float] = {
    0.5: 15.0,
    0.75: 20.0,
    1.0: 25.0,
    1.25: 32.0,
    1.5: 40.0,
    2.0: 50.0,
    2.5: 65.0,
    3.0: 80.0,
    4.0: 100.0,
    5.0: 125.0,
    6.0: 150.0,
    8.0: 200.0,
    10.0: 250.0,
    12.0: 300.0,
}


def nps_to_mm(inches: float) -> float:
    """Convert nominal size in inches (NPS) to nominal millimetre (DN) designator."""
    dn = _NPS_TO_DN_MM.get(float(inches))
    if dn is not None:
        return dn
    return float(inches) * 25.0


npsToMm = nps_to_mm


def mm_to_nps(mm: float) -> float:
    """Convert nominal millimetre (DN) designator back to inches (NPS)."""
    best_nps: float | None = None
    best_err = math.inf
    val = float(mm)
    for nps, dn in _NPS_TO_DN_MM.items():
        err = abs(dn - val)
        if err < best_err:
            best_err = err
            best_nps = nps
    if best_nps is not None and best_err <= 1.0:
        return best_nps
    return val / 25.0


mmToNps = mm_to_nps


def _dart_round_positive(x: float) -> int:
    return int(math.floor(x + 0.5))


PIPE_PRODUCTS_VERIFY_CHECKLIST: list[StandardValue[Any]] = [
    *[
        StandardValue(
            prod.value,
            unit="pipe product",
            citation=(
                f"{spec.label} — HW-C={spec.hazen_williams_c}, "
                f"ε={spec.roughness.in_millimeters} mm"
                + (
                    ""
                    if spec.pressure_rating is None
                    else f", PN={_dart_round_positive(spec.pressure_rating.in_bar)} bar"
                )
            ),
            verified=False,
            status=spec.status,
            note=spec.note,
        )
        for prod, spec in PIPE_PRODUCT_SPECS.items()
    ],
    StandardValue(
        "NPS→DN nominal size mapping (½″…12″)",
        unit="mapping",
        citation="ISO 6708 / ASME B36 nominal designators (NOT an SNI clause)",
        verified=False,
        status=VerificationStatus.notAnSniClause,
        note=(
            "NPS is a dimensionless designator; the mm column is the rounded DN "
            "(1″→DN25, not 25.4 mm). General international practice, not an SNI "
            "clause. Off-ladder ≥14″ uses DN = 25 × NPS."
        ),
    ),
]
pipe_products_verify_checklist = PIPE_PRODUCTS_VERIFY_CHECKLIST
pipeProductsVerifyChecklist = PIPE_PRODUCTS_VERIFY_CHECKLIST


# ===========================================================================
# 2. Duct Products (ported from standards/duct_products.dart)
# ===========================================================================


class DuctProduct(_DartStrEnum):
    """A duct product an engineer specifies per segment."""
    bjls = "bjls"
    pu = "pu"


def duct_label_for(product: DuctProduct) -> str:
    prod = DuctProduct(product)
    if prod is DuctProduct.bjls:
        return "BJLS (galvanized steel)"
    if prod is DuctProduct.pu:
        return "PU pre-insulated panel"
    raise ValueError(f"Unknown DuctProduct: {product!r}")


ductLabelFor = duct_label_for

_BJLS_ROUGHNESS = Roughness(9.0e-5)  # 0.09 mm, galvanised steel
_PU_ROUGHNESS = Roughness(3.0e-5)  # 0.03 mm, smooth PU panel


def duct_roughness_for(product: DuctProduct) -> Roughness:
    prod = DuctProduct(product)
    if prod is DuctProduct.bjls:
        return _BJLS_ROUGHNESS
    if prod is DuctProduct.pu:
        return _PU_ROUGHNESS
    raise ValueError(f"Unknown DuctProduct: {product!r}")


ductRoughnessFor = duct_roughness_for

_BJLS_GAUGE_LADDER_MM: tuple[tuple[float, float], ...] = (
    (450.0, 0.50),
    (750.0, 0.60),
    (1200.0, 0.70),
    (1800.0, 0.80),
    (2100.0, 1.00),
)
_BJLS_THICKNESS_ABOVE_LADDER_MM: float = 1.20


def bjls_thickness_mm(largest_side_mm: float) -> float:
    """Automatic BJLS sheet thickness (mm) for a duct whose largest side is largest_side_mm."""
    for bound, thickness in _BJLS_GAUGE_LADDER_MM:
        if largest_side_mm <= bound:
            return thickness
    return _BJLS_THICKNESS_ABOVE_LADDER_MM


bjlsThicknessMm = bjls_thickness_mm

_PU_DEFAULT_PANEL_THICKNESS_MM: float = 20.0


def pu_panel_thickness_mm(
    panel_thickness_mm: float | None = None,
    *,
    panelThicknessMm: float | None = None,
) -> float:
    """PU pre-insulated rigid-panel thickness (mm), defaulting to 20 mm."""
    pt = panelThicknessMm if panelThicknessMm is not None else panel_thickness_mm
    return float(pt) if pt is not None else _PU_DEFAULT_PANEL_THICKNESS_MM


puPanelThicknessMm = pu_panel_thickness_mm

BJLS_SHEET_WIDTH_M: float = 1.22
bjls_sheet_width_m: float = BJLS_SHEET_WIDTH_M
bjlsSheetWidthM: float = BJLS_SHEET_WIDTH_M

BJLS_SHEET_LENGTH_M: float = 2.44
bjls_sheet_length_m: float = BJLS_SHEET_LENGTH_M
bjlsSheetLengthM: float = BJLS_SHEET_LENGTH_M

PU_PANEL_WIDTH_M: float = 1.2
pu_panel_width_m: float = PU_PANEL_WIDTH_M
puPanelWidthM: float = PU_PANEL_WIDTH_M

PU_PANEL_LENGTH_M: float = 4.0
pu_panel_length_m: float = PU_PANEL_LENGTH_M
puPanelLengthM: float = PU_PANEL_LENGTH_M


def duct_sheet_area_m2(product: DuctProduct) -> float:
    """Area (m^2) of one standard stock sheet/panel of a duct product."""
    if DuctProduct(product) is DuctProduct.pu:
        return PU_PANEL_WIDTH_M * PU_PANEL_LENGTH_M
    return BJLS_SHEET_WIDTH_M * BJLS_SHEET_LENGTH_M


ductSheetAreaM2 = duct_sheet_area_m2

DUCT_PRODUCTS_VERIFY_CHECKLIST: list[StandardValue[Any]] = [
    StandardValue(
        "BJLS automatic sheet-gauge ladder (0.50–1.20 mm by duct size)",
        unit="gauge table",
        citation=(
            "SMACNA HVAC Duct Construction Standards / SNI 03-6572-2001 (NOT "
            "confirmed verbatim)"
        ),
        verified=False,
        status=VerificationStatus.secondarySource,
        note=(
            "BJLS (galvanized steel) sheet thickness vs largest duct side: "
            "≤450→0.50, ≤750→0.60, ≤1200→0.70, ≤1800→0.80, ≤2100→1.00, "
            ">2100→1.20 mm. Metric equivalents of the SMACNA low-pressure US "
            "gauges; size break-points representative. VERIFY against SMACNA + "
            "SNI 03-6572."
        ),
    ),
    StandardValue(
        "PU pre-insulated panel thickness (default 20 mm)",
        unit="mm",
        citation="PU panel manufacturer data (NOT confirmed verbatim)",
        verified=False,
        status=VerificationStatus.secondarySource,
        note=(
            "PU = polyurethane pre-insulated rigid sandwich panel; fixed-ish "
            "board thickness (common 20 / 25 / 30 mm), not gauge-selected by duct "
            "size. Default 20 mm. VERIFY against the panel manufacturer datasheet."
        ),
    ),
    StandardValue(
        "PU pre-insulated panel air roughness (ε ≈ 0.03 mm)",
        unit="mm",
        citation="Representative smooth-panel value (NOT confirmed verbatim)",
        verified=False,
        status=VerificationStatus.secondarySource,
        note=(
            "PU duct absolute wall roughness ε ≈ 3.0e-5 m (0.03 mm) — smoother "
            "than galvanised steel (ε ≈ 0.09 mm), so PU air friction is lower. No "
            "official PU figure in SMACNA / SNI 03-6572; representative value. "
            "Now feeds the fan-static (Darcy) solve. VERIFY against the PU panel "
            "manufacturer datasheet."
        ),
    ),
]
duct_products_verify_checklist = DUCT_PRODUCTS_VERIFY_CHECKLIST
ductProductsVerifyChecklist = DUCT_PRODUCTS_VERIFY_CHECKLIST


# ===========================================================================
# 3. Custom Fixtures (ported from standards/custom_fixture.dart)
# ===========================================================================


@dataclass(frozen=True, init=False, slots=True)
class CustomFixture:
    """A user-defined fixture type with its supply (UBAP) + drainage (DFU) loads."""
    id: str
    name: str
    supply_units: float
    drainage_units: float
    default_mounting_height: Length | None
    is_flush_valve: bool
    is_water_closet: bool

    def __init__(
        self,
        *,
        id: str,  # noqa: A002
        name: str,
        supply_units: float = 0.0,
        drainage_units: float = 0.0,
        default_mounting_height: Length | None = None,
        is_flush_valve: bool = False,
        is_water_closet: bool = False,
        supplyUnits: float | None = None,
        drainageUnits: float | None = None,
        defaultMountingHeight: Length | None = None,
        isFlushValve: bool | None = None,
        isWaterCloset: bool | None = None,
    ) -> None:
        su = supplyUnits if supplyUnits is not None else supply_units
        du = drainageUnits if drainageUnits is not None else drainage_units
        mh = defaultMountingHeight if defaultMountingHeight is not None else default_mounting_height
        fv = isFlushValve if isFlushValve is not None else is_flush_valve
        wc = isWaterCloset if isWaterCloset is not None else is_water_closet
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "supply_units", float(su))
        object.__setattr__(self, "drainage_units", float(du))
        object.__setattr__(self, "default_mounting_height", mh)
        object.__setattr__(self, "is_flush_valve", bool(fv))
        object.__setattr__(self, "is_water_closet", bool(wc))

    @property
    def supplyUnits(self) -> float:
        return self.supply_units

    @property
    def drainageUnits(self) -> float:
        return self.drainage_units

    @property
    def defaultMountingHeight(self) -> Length | None:
        return self.default_mounting_height

    @property
    def isFlushValve(self) -> bool:
        return self.is_flush_valve

    @property
    def isWaterCloset(self) -> bool:
        return self.is_water_closet

    def copy_with(
        self,
        *,
        id: str | None = None,  # noqa: A002
        name: str | None = None,
        supply_units: float | None = None,
        drainage_units: float | None = None,
        default_mounting_height: Length | None = None,
        clear_default_mounting_height: bool = False,
        is_flush_valve: bool | None = None,
        is_water_closet: bool | None = None,
        supplyUnits: float | None = None,
        drainageUnits: float | None = None,
        defaultMountingHeight: Length | None = None,
        clearDefaultMountingHeight: bool | None = None,
        isFlushValve: bool | None = None,
        isWaterCloset: bool | None = None,
    ) -> CustomFixture:
        su = supplyUnits if supplyUnits is not None else supply_units
        du = drainageUnits if drainageUnits is not None else drainage_units
        mh = defaultMountingHeight if defaultMountingHeight is not None else default_mounting_height
        clr = (
            clearDefaultMountingHeight
            if clearDefaultMountingHeight is not None
            else clear_default_mounting_height
        )
        fv = isFlushValve if isFlushValve is not None else is_flush_valve
        wc = isWaterCloset if isWaterCloset is not None else is_water_closet
        return CustomFixture(
            id=id if id is not None else self.id,
            name=name if name is not None else self.name,
            supply_units=su if su is not None else self.supply_units,
            drainage_units=du if du is not None else self.drainage_units,
            default_mounting_height=None if clr else (mh if mh is not None else self.default_mounting_height),
            is_flush_valve=fv if fv is not None else self.is_flush_valve,
            is_water_closet=wc if wc is not None else self.is_water_closet,
        )

    copyWith = copy_with

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "supplyUnits": self.supply_units,
            "drainageUnits": self.drainage_units,
        }
        if self.default_mounting_height is not None:
            out["mountingHeight_m"] = self.default_mounting_height.meters
        out["isFlushValve"] = self.is_flush_valve
        if self.is_water_closet:
            out["isWaterCloset"] = True
        return out

    toJson = to_json

    @staticmethod
    def _is_num(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    @classmethod
    def from_json(cls, raw: Any) -> CustomFixture | None:
        if not isinstance(raw, Mapping):
            return None
        fid = raw.get("id")
        fname = raw.get("name")
        if not isinstance(fid, str) or not fid or not isinstance(fname, str):
            return None
        mh = raw.get("mountingHeight_m")

        def units(v: Any) -> float:
            if not cls._is_num(v):
                return 0.0
            d = float(v)
            return d if (math.isfinite(d) and d > 0.0) else 0.0

        return cls(
            id=fid,
            name=fname,
            supply_units=units(raw.get("supplyUnits")),
            drainage_units=units(raw.get("drainageUnits")),
            default_mounting_height=Length(float(mh)) if cls._is_num(mh) else None,
            is_flush_valve=raw.get("isFlushValve") is True,
            is_water_closet=raw.get("isWaterCloset") is True,
        )

    fromJson = from_json
