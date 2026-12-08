"""Air-velocity sanity checks — recommended velocity bands for ducts and terminals.

Ported verbatim from packages/mechx_engine/lib/sizing/air_velocity.dart.
Judges actual duct mean velocities and terminal face velocities against
recommended low-pressure HVAC bands without resizing anything.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from ..units import Area, FlowRate, Velocity
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases
from .grille_sizing import GrilleApplication, recommended_face_velocity


def _to_fixed(val: float, digits: int) -> str:
    if val == 0.0:
        val = 0.0
    q = Decimal(10) ** -digits
    return str(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


# ── Recommended velocity bands (general practice — // VERIFY) ──────────────

k_supply_duct_velocity_min: Velocity = Velocity(3.0)
k_supply_duct_velocity_max: Velocity = Velocity(7.0)

k_supply_face_velocity_min: Velocity = Velocity(1.0)
k_supply_face_velocity_max: Velocity = Velocity(3.0)

k_return_face_velocity_min: Velocity = Velocity(1.0)
k_return_face_velocity_max: Velocity = Velocity(4.0)

k_extract_duct_velocity_min: Velocity = Velocity(2.0)
k_extract_duct_velocity_max: Velocity = Velocity(6.0)


# ── One face-velocity limit per terminal kind and application ──────────────


class AirTerminalKind(DartStrEnum):
    """Terminal kinds whose face velocity is judged."""

    supply = "supply"
    returnOrExhaust = "returnOrExhaust"


@dual_kwargs
def terminal_kind_face_velocity_cap(kind: AirTerminalKind | str) -> Velocity:
    """The kind's checker cap: supply 3.0 m/s, return/exhaust 4.0 m/s."""
    return (
        k_supply_face_velocity_max
        if AirTerminalKind(kind) == AirTerminalKind.supply
        else k_return_face_velocity_max
    )


@dual_kwargs
def terminal_face_velocity_max(
    kind: AirTerminalKind | str,
    application: GrilleApplication | str | None = None,
) -> Velocity:
    """Backlog F-2 — the ONE maximum face velocity for kind serving application."""
    cap = terminal_kind_face_velocity_cap(kind)
    if application is None:
        return cap
    return Velocity(
        min(
            recommended_face_velocity(application).meters_per_second,
            cap.meters_per_second,
        )
    )


# ── Verdict + result ───────────────────────────────────────────────────────


class VelocityBandVerdict(DartStrEnum):
    """Where an air velocity sits relative to its recommended band."""

    ok = "ok"
    tooLow = "tooLow"
    tooHigh = "tooHigh"


@dual_dataclass
class VelocityCheck:
    """Outcome of checking one air velocity against a min–max band."""

    actual: Velocity
    min: Velocity
    max: Velocity
    verdict: VelocityBandVerdict

    @property
    def is_warning(self) -> bool:
        return self.verdict != VelocityBandVerdict.ok

    @property
    def message(self) -> str:
        v = _to_fixed(self.actual.meters_per_second, 1)
        if self.verdict == VelocityBandVerdict.ok:
            return f"{v} m/s — OK"
        if self.verdict == VelocityBandVerdict.tooLow:
            lo = _to_fixed(self.min.meters_per_second, 1)
            return f"{v} m/s — too low (< {lo})"
        hi = _to_fixed(self.max.meters_per_second, 1)
        return f"{v} m/s — too high (> {hi})"


# ── Checks ─────────────────────────────────────────────────────────────────


@dual_kwargs
def check_velocity_band(
    actual: Velocity,
    min: Velocity,  # noqa: A002
    max: Velocity,  # noqa: A002
) -> VelocityCheck:
    """Judge actual against a min–max band. Non-positive velocity is reported as ok."""
    v = actual.meters_per_second
    if v <= 0.0:
        verdict = VelocityBandVerdict.ok
    elif v < min.meters_per_second:
        verdict = VelocityBandVerdict.tooLow
    elif v > max.meters_per_second:
        verdict = VelocityBandVerdict.tooHigh
    else:
        verdict = VelocityBandVerdict.ok
    return VelocityCheck(actual=actual, min=min, max=max, verdict=verdict)


@dual_kwargs
def check_supply_duct_velocity(actual: Velocity) -> VelocityCheck:
    """Check a supply duct's mean velocity against the supply-duct band."""
    return check_velocity_band(
        actual,
        min=k_supply_duct_velocity_min,
        max=k_supply_duct_velocity_max,
    )


@dual_kwargs
def check_extract_duct_velocity(actual: Velocity) -> VelocityCheck:
    """Check a return/exhaust duct's mean velocity against the shared extract-duct band."""
    return check_velocity_band(
        actual,
        min=k_extract_duct_velocity_min,
        max=k_extract_duct_velocity_max,
    )


@dual_kwargs
def face_velocity_for(
    airflow: FlowRate,
    gross_face_area: Area,
    free_area_ratio: float = 0.8,
) -> Velocity:
    """Mean face velocity (m/s) through gross_face_area with free_area_ratio."""
    free_m2 = gross_face_area.square_meters * free_area_ratio
    if free_m2 <= 0.0:
        return Velocity(0.0)
    return Velocity(airflow.cubic_meters_per_second / free_m2)


@dual_kwargs
def check_supply_face_velocity(actual: Velocity) -> VelocityCheck:
    """Check a supply diffuser's face velocity against the supply-face band."""
    return check_velocity_band(
        actual,
        min=k_supply_face_velocity_min,
        max=k_supply_face_velocity_max,
    )


@dual_kwargs
def check_return_face_velocity(actual: Velocity) -> VelocityCheck:
    """Check a return / exhaust grille's face velocity against the return-face band."""
    return check_velocity_band(
        actual,
        min=k_return_face_velocity_min,
        max=k_return_face_velocity_max,
    )


@dual_kwargs
def check_terminal_face_velocity(
    actual: Velocity,
    kind: AirTerminalKind | str,
    application: GrilleApplication | str | None = None,
    open_min: bool = False,
) -> VelocityCheck:
    """Backlog F-2 — check a terminal's face velocity against its kind & application band."""
    resolved_kind = AirTerminalKind(kind)
    min_v = (
        Velocity(0.0)
        if open_min
        else (
            k_supply_face_velocity_min
            if resolved_kind == AirTerminalKind.supply
            else k_return_face_velocity_min
        )
    )
    return check_velocity_band(
        actual,
        min=min_v,
        max=terminal_face_velocity_max(resolved_kind, application),
    )


export_camel_aliases(globals())
