"""§8 hot-water recirculation sizing path.

Ported verbatim from packages/mechx_engine/lib/sizing/hot_water.dart.
Composes the steady-state recirculation energy balance Q = heatLoss / (ρ·c·ΔT),
Hazen–Williams loop friction (return leg + optional supply path with parallel-loop
flow shares), and §8 pump/motor selection.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ..hydraulics import head_loss_hazen_williams
from ..standards.profile import StandardValue, VerificationStatus
from ..units import Diameter, FlowRate, Head, Length, Power
from ._types import dual_dataclass, dual_kwargs, export_camel_aliases

if TYPE_CHECKING:
    from .pump import PumpDuty

# Specific heat capacity of water at constant pressure, c [J/(kg·K)]. // VERIFY
WATER_SPECIFIC_HEAT: float = 4186.0
water_specific_heat: float = WATER_SPECIFIC_HEAT

# Assumed hot-water FLOW (supply) temperature leaving the heater/calorifier (°C). // VERIFY
K_HOT_WATER_FLOW_TEMP_C: float = 60.0
k_hot_water_flow_temp_c: float = K_HOT_WATER_FLOW_TEMP_C

# Anti-Legionella minimum acceptable RETURN temperature (°C) for the recirculation loop. // VERIFY
K_LEGIONELLA_MIN_RETURN_TEMP_C: float = 55.0
k_legionella_min_return_temp_c: float = K_LEGIONELLA_MIN_RETURN_TEMP_C

# Round 16 — default inside diameter of an UNDRAWN recirculation return leg (DN20). // VERIFY
K_DEFAULT_RECIRC_RETURN_DIAMETER: Diameter = Diameter(0.020)
k_default_recirc_return_diameter: Diameter = K_DEFAULT_RECIRC_RETURN_DIAMETER

# Round 26 — developed length (m) above which a hot-water system is ASSUMED to need recirculation.
K_RECIRC_MIN_DEVELOPED_LENGTH_M: float = 15.0
k_recirc_min_developed_length_m: float = K_RECIRC_MIN_DEVELOPED_LENGTH_M


@dual_dataclass
class SupplyPathSegment:
    """One segment along the circulated supply path ({Length length, Diameter diameter})."""

    length: Length
    diameter: Diameter

    def __iter__(self):
        yield self.length
        yield self.diameter


def _unpack_supply_segment(seg: Any) -> tuple[Length, Diameter]:
    if hasattr(seg, "length") and hasattr(seg, "diameter"):
        return (seg.length, seg.diameter)
    if isinstance(seg, Mapping):
        return (seg["length"], seg["diameter"])
    if isinstance(seg, (tuple, list)) and len(seg) == 2:
        return (seg[0], seg[1])
    raise TypeError(f"Unsupported supply_path segment: {seg!r}")


@dual_dataclass
class HotWaterRecircDesign:
    """The sized recirculation duty: circulating flow, loop friction head, and recirc pump."""

    recirc_flow: FlowRate
    loop_head: Head
    pump: PumpDuty
    return_temp_c: float
    loop_length: Length = Length(0.0)

    @property
    def legionella_risk(self) -> bool:
        """True when modelled return_temp_c falls below k_legionella_min_return_temp_c."""
        return self.return_temp_c < k_legionella_min_return_temp_c


@dual_kwargs
def size_hot_water_recirculation(
    heat_loss: Power,
    loop_length: Length,
    return_diameter: Diameter,
    allowable_drop_k: float = 5.0,
    flow_temp_c: float = K_HOT_WATER_FLOW_TEMP_C,
    hazen_williams_c: float = 150.0,
    density: float = 1000.0,
    supply_path: Sequence[Any] = (),
    supply_path_flow_shares: Sequence[float] | None = None,
) -> HotWaterRecircDesign:
    """Size a hot-water recirculation loop."""
    assert heat_loss.watts >= 0.0, "heatLoss must be non-negative"
    assert allowable_drop_k > 0.0, "allowableDropK must be positive"
    assert return_diameter.meters > 0.0, "returnDiameter must be positive"
    assert loop_length.meters >= 0.0, "loopLength must be non-negative"

    # Energy balance: Q = heatLoss / (ρ · c · ΔT) [m³/s].
    recirc_flow = FlowRate(
        heat_loss.watts / (density * water_specific_heat * allowable_drop_k)
    )

    loop_head_m = head_loss_hazen_williams(
        flow=recirc_flow,
        length=loop_length,
        diameter=return_diameter,
        hazen_williams_c=hazen_williams_c,
    ).meters

    assert (
        supply_path_flow_shares is None
        or len(supply_path_flow_shares) == len(supply_path)
    ), "supplyPathFlowShares length must match supplyPath length"

    for i, raw_seg in enumerate(supply_path):
        seg_len, seg_diam = _unpack_supply_segment(raw_seg)
        if seg_len.meters <= 0.0 or seg_diam.meters <= 0.0:
            continue
        share = (
            float(supply_path_flow_shares[i])
            if supply_path_flow_shares is not None
            else 1.0
        )
        if share <= 0.0:
            continue
        loop_head_m += head_loss_hazen_williams(
            flow=FlowRate(recirc_flow.cubic_meters_per_second * share),
            length=seg_len,
            diameter=seg_diam,
            hazen_williams_c=hazen_williams_c,
        ).meters

    loop_head = Head(loop_head_m)

    from .pump import size_pump

    pump = size_pump(flow=recirc_flow, head=loop_head)
    return_temp_c = flow_temp_c - allowable_drop_k

    return HotWaterRecircDesign(
        recirc_flow=recirc_flow,
        loop_head=loop_head,
        pump=pump,
        return_temp_c=return_temp_c,
        loop_length=loop_length,
    )


@dual_kwargs
def heat_loss_from_length(
    loop_length: Length,
    loss_per_metre_w: float = 25.0,
) -> Power:
    """Convenience estimate of loop heat_loss from its length: loopLength [m] * lossPerMetreW [W/m]."""
    return Power(loop_length.meters * loss_per_metre_w)


# Round 12 — unverified constants behind the printed hot-water recirculation line.
hot_water_recirc_verify_checklist: list[StandardValue[Any]] = [
    StandardValue(
        25.0,
        unit="W/m",
        citation="HW recirculation loop heat loss (heatLossFromLength default)",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Representative 25 W/m loss for insulated DN pipe — general "
            "practice; verify against the insulation specification."
        ),
    ),
    StandardValue(
        water_specific_heat,
        unit="J/(kg·K)",
        citation="Specific heat of water cp",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Physical property 4186 J/(kg·K) at ~20 °C (varies slightly with "
            "temperature) — not an SNI clause."
        ),
    ),
    StandardValue(
        k_recirc_min_developed_length_m,
        unit="m",
        citation="IPC 607.2 / UPC — HW circulation threshold (developed length)",
        status=VerificationStatus.notAnSniClause,
        note=(
            "Recirculation is assumed only when no return is drawn AND the "
            "developed length heater → farthest fixture exceeds 15 m (~50 ft) — "
            "general practice, not an SNI clause."
        ),
    ),
]

export_camel_aliases(globals())
