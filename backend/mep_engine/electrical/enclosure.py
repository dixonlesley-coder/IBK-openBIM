"""Enclosure sizing + thermal estimate (A8c, post-processing pass): estimate an
assembly's W×H×D, sheet thickness, ventilation method, internal temperature rise
and IP recommendation from an already-computed ElectricalPanelResult.

Ported from PanelMaker `engine/{enclosure,enclosureThermal}.ts` +
`standards/{enclosure,enclosureThermal}.ts`. The DIN-module count is ESTIMATED
from the panel result via device_modules: an MCB-family device is narrow, sized
by pole count plus a 2-module RCD header on an RCD-protected way; an MCCB-family
device is a wide moulded-case frame sized by its rating band; an ACB is a fixed
power-breaker frame. A reserved spare way adds 1 module. Rows pack 24 modules;
the WIDTH follows the widest ACTUAL row; ventilation and temperature rise follow
IEC 60890 / IEC 61439-1 §9.3.2.

First-pass engineering estimates — verify against the actual device losses, the
manufacturer's enclosure data and PUIL 2011.

Ported verbatim from packages/mechx_engine/lib/electrical/enclosure.dart.
"""
from __future__ import annotations

import math
from typing import NamedTuple

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..standards.puil import BreakerClass
from ..units import Power
from .panel_results import ElectricalPanelResult
from .sizing import _dart_round

# ---------------------------------------------------------------------------
# Local standards constants. Tier: notAnSniClause engineering estimates.
# ---------------------------------------------------------------------------

# Width of one DIN module / breaker pole (mm). VERIFY (notAnSniClause).
din_module_width_mm: float = 18.0
# Vertical pitch between DIN-rail rows including wiring gutter (mm).
din_row_pitch_mm: float = 150.0
# Usable modules per DIN row before a new row is started.
modules_per_row: int = 24
# Top/bottom margin for glands, bending space and clearances (mm).
enclosure_vertical_margin_mm: float = 200.0
# Side margin plus busbar chamber + wiring gutter allowance (mm).
enclosure_side_margin_mm: float = 150.0
# Default enclosure depth for wall-mount panels (mm).
enclosure_depth_wall_mm: float = 200.0
# Default enclosure depth when floor-standing / VFD gear is present (mm).
enclosure_depth_floor_mm: float = 400.0
# Extra DIN modules added for an RCD device on a protected way.
rcd_modules: int = 2


class MccbFrameBand(NamedTuple):
    """Dart record ({double maxRatingA, double frameWidthMm})."""
    max_rating_a: float
    frame_width_mm: float

    @property
    def maxRatingA(self) -> float:
        return self.max_rating_a

    @property
    def frameWidthMm(self) -> float:
        return self.frame_width_mm


# Representative MCCB (moulded-case) frame widths (mm), banded by rating.
# VERIFY (notAnSniClause): representative frame widths, not a certified drawing.
mccb_frame_bands: list[MccbFrameBand] = [
    MccbFrameBand(max_rating_a=125.0, frame_width_mm=90.0),
    MccbFrameBand(max_rating_a=250.0, frame_width_mm=105.0),
    MccbFrameBand(max_rating_a=math.inf, frame_width_mm=140.0),
]

# Representative ACB frame width (mm) — NEVER narrower than the widest MCCB band.
# VERIFY (notAnSniClause).
acb_frame_width_mm: float = 330.0
# Surface heat-transfer coefficient k for a painted sheet-steel enclosure (W/m²K).
# VERIFY (notAnSniClause): IEC 60890 representative ≈ 5.5.
enclosure_heat_w_per_m2k: float = 5.5
# Allowable internal air-temperature rise (K) above ambient.
# VERIFY (notAnSniClause): practical 35 K cabinet-air ceiling (IEC 61439-1 §9.3.2).
max_internal_temp_rise_k: float = 35.0


class Ventilation(_DartStrEnum):
    """Cooling method options."""
    natural = "natural"
    fanFilter = "fanFilter"
    forced = "forced"
    heatExchanger = "heatExchanger"

    @property
    def label(self) -> str:
        if self is Ventilation.natural:
            return "natural"
        if self is Ventilation.fanFilter:
            return "fan-filter"
        if self is Ventilation.forced:
            return "forced"
        return "heat-exchanger"


def ventilation_for(total_heat_w: float) -> Ventilation:
    """Cooling method recommended for a given internal heat dissipation (W)."""
    # VERIFY (notAnSniClause): heat-load → cooling thresholds (50 / 200 / 500 W).
    if total_heat_w < 50:
        return Ventilation.natural
    if total_heat_w < 200:
        return Ventilation.fanFilter
    if total_heat_w < 500:
        return Ventilation.forced
    return Ventilation.heatExchanger


# Representative power loss of one MCB pole at rated current (W). VERIFY (notAnSniClause).
mcb_loss_per_pole_w: float = 3.0
# Representative power loss of one MCCB pole at rated current (W).
mccb_loss_per_pole_w: float = 15.0
# Representative power loss of one ACB pole at rated current (W).
acb_loss_per_pole_w: float = 60.0
# Copper resistivity at a representative busbar operating temperature (Ω·m).
# VERIFY (notAnSniClause): ρ_Cu(70 °C), IEC 60228 / IEC 61439 practice.
copper_resistivity_ohm_m: float = 1.72e-8 * (1 + 0.00393 * 50)


def switchgear_loss_w(panel: ElectricalPanelResult) -> float:
    """Load-dependent switchgear dissipation of an assembly (W), the IEC 60890 input.

      P = Σ_ways (Ib/In)² · P_pole · poles
        + (I_demand/In_inc)² · P_pole · poles_inc
        + n_cond · I_demand² · ρ_Cu · L / A_bus
    """

    def pole(c: BreakerClass) -> float:
        if c is BreakerClass.mcb:
            return mcb_loss_per_pole_w
        if c is BreakerClass.mccb:
            return mccb_loss_per_pole_w
        return acb_loss_per_pole_w

    def device(i: float, in_a: float, c: BreakerClass, poles: int) -> float:
        if in_a <= 0:
            return 0
        r = i / in_a
        return r * r * pole(c) * poles

    w = 0.0
    for c in panel.circuits:
        w += device(
            c.design_current.amperes,
            c.breaker.rating_a.amperes,
            c.breaker.device_class,
            3 if c.three_phase else 1,
        )
    demand_a = panel.demand_current.amperes
    inc = panel.incomer
    w += device(demand_a, inc.breaker.rating_a.amperes, inc.breaker.device_class, inc.poles)
    csa_m2 = panel.busbar.csa_mm2 * 1e-6
    if csa_m2 > 0:
        modules = estimate_panel_modules(panel)
        rows = max(1, math.ceil(modules / modules_per_row))
        length_m = _round_up_to(rows * din_row_pitch_mm + enclosure_vertical_margin_mm, 50) / 1000
        n_cond = 3 if inc.poles >= 3 else 2
        w += n_cond * demand_a * demand_a * copper_resistivity_ohm_m * length_m / csa_m2
    return w


def sheet_thickness_mm(largest_dimension_mm: float) -> float:
    """Sheet-metal body thickness (mm) as a function of the largest dimension."""
    # VERIFY (notAnSniClause): gauge-vs-size rule of thumb.
    if largest_dimension_mm <= 600:
        return 1.2
    if largest_dimension_mm <= 1000:
        return 1.5
    if largest_dimension_mm <= 1600:
        return 2.0
    return 2.5


class RecommendedIp(NamedTuple):
    """Dart record ({String code, String note})."""
    code: str
    note: str


def recommended_ip() -> RecommendedIp:
    """Recommended ingress-protection code + rationale for the default indoor environment."""
    # VERIFY (notAnSniClause): IP recommendation library (indoor default).
    return RecommendedIp(
        code="IP41",
        note=(
            "Indoor clean/dry area: IP31 (drip) to IP41 — keeps fingers and "
            "falling dirt out."
        ),
    )


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------

def _round_up_to(v: float, step: float) -> float:
    return math.ceil(v / step) * step


def _round(v: float, dp: int = 1) -> float:
    f = math.pow(10, dp)
    return _dart_round(v * f) / f


def _effective_area_m2(w_mm: float, h_mm: float, d_mm: float) -> float:
    """Effective heat-dissipating surface area (m²) — five of six faces (IEC 60890)."""
    w = max(0, w_mm) / 1000
    h = max(0, h_mm) / 1000
    d = max(0, d_mm) / 1000
    front = w * h
    top = w * d
    bottom = w * d
    left = h * d
    right = h * d
    return front + top + bottom + left + right


@dual_kwargs
def device_modules(
    *,
    device_class: str,
    poles: int,
    rating_a: float | None = None,
    rcd_required: bool = False,
) -> int:
    """Estimated DIN-module width of one outgoing/incoming device.

    MCB-family devices are narrow (poles + RCD header); MCCB devices come from their
    rating band; an ACB is a fixed frame. device_class is matched case-insensitively;
    anything else is treated as the narrow MCB-like default.
    """
    cls = str(device_class).upper()
    if cls == BreakerClass.acb.code:
        return math.ceil(acb_frame_width_mm / din_module_width_mm)
    if cls == BreakerClass.mccb.code:
        rating = rating_a if rating_a is not None else 0
        for band in mccb_frame_bands:
            if rating <= band.max_rating_a:
                return math.ceil(band.frame_width_mm / din_module_width_mm)
        return math.ceil(mccb_frame_bands[-1].frame_width_mm / din_module_width_mm)
    return poles + (rcd_modules if rcd_required else 0)


def _class_code(c: BreakerClass) -> str:
    return c.code


def estimate_panel_modules(panel: ElectricalPanelResult) -> int:
    """Estimate the total DIN-module count for a panel result."""
    incomer = panel.incomer
    modules = device_modules(
        device_class=_class_code(incomer.breaker.device_class),
        poles=incomer.poles,
        rating_a=incomer.breaker.rating_a.amperes,
    )
    for c in panel.circuits:
        modules += device_modules(
            device_class=_class_code(c.breaker.device_class),
            poles=3 if c.three_phase else 1,
            rating_a=c.breaker.rating_a.amperes,
            rcd_required=c.rcd.required,
        )
    modules += panel.spare_ways_reserved
    return max(1, modules)


# ---------------------------------------------------------------------------
# Result type.
# ---------------------------------------------------------------------------

@dual_dataclass
class EnclosureResult:
    """Estimated enclosure geometry, sheet, ventilation and thermal verification."""
    width_mm: float
    height_mm: float
    depth_mm: float
    sheet_mm: float
    modules: int
    rows: int
    ventilation: Ventilation
    temp_rise_k: float
    within_temp_limit: bool
    ip: str
    verify_items: tuple[str, ...]


@dual_kwargs
def estimate_enclosure(
    panel: ElectricalPanelResult,
    *,
    heat: Power = Power(0),
    has_floor_gear: bool = False,
) -> EnclosureResult:
    """Estimate the enclosure for a panel result.

      rows         = ceil(modules / 24)
      widthModules = min(modules, 24)
      width        = roundUp(widthModules·18 + 2·150, 50)
      height       = roundUp(rows·150 + 200, 50)
      depth        = hasFloorGear ? 400 : 200
    """
    modules = estimate_panel_modules(panel)
    rows = max(1, math.ceil(modules / modules_per_row))
    width_modules = min(modules, modules_per_row)

    width_mm = _round_up_to(
        width_modules * din_module_width_mm + 2 * enclosure_side_margin_mm, 50
    )
    height_mm = _round_up_to(rows * din_row_pitch_mm + enclosure_vertical_margin_mm, 50)
    depth_mm = enclosure_depth_floor_mm if has_floor_gear else enclosure_depth_wall_mm
    largest = max(width_mm, height_mm, depth_mm)

    heat_w = max(0.0, heat.watts)
    area = _effective_area_m2(width_mm, height_mm, depth_mm)
    temp_rise_k = heat_w / (enclosure_heat_w_per_m2k * area) if area > 0 else math.inf

    return EnclosureResult(
        width_mm=width_mm,
        height_mm=height_mm,
        depth_mm=depth_mm,
        sheet_mm=sheet_thickness_mm(largest),
        modules=modules,
        rows=rows,
        ventilation=ventilation_for(heat_w),
        temp_rise_k=_round(temp_rise_k, 1) if math.isfinite(temp_rise_k) else temp_rise_k,
        within_temp_limit=temp_rise_k <= max_internal_temp_rise_k,
        ip=recommended_ip().code,
        verify_items=(
            "DIN-module count is ESTIMATED from breaker poles/MCCB frame width + RCD "
            "modules + reserved spare ways — verify against the actual mounted "
            "device widths.",
            "Enclosure geometry (DIN pitch, margins, depth) — verify against the "
            "enclosure manufacturer data.",
            "Sheet thickness, ventilation thresholds + IEC 60890 temp-rise (5.5 W/m²K, "
            "35 K) — verify against measured device losses + PUIL 2011.",
            "Switchgear heat uses representative per-pole losses at In (MCB 3 W, "
            "MCCB 15 W, scaled by (Ib/In)²) + busbar I²R (ρ_Cu at 70 °C over the "
            "enclosure height) — verify against the manufacturer loss data.",
        ),
    )


export_camel_aliases(globals())
