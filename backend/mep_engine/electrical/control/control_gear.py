"""Control-circuit auxiliary sizing: control-transformer VA, coil burden, and control-fuse selection.

Ported verbatim from packages/mechx_engine/lib/electrical/control/control_gear.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

from ...units import ApparentPower, Current


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(x: float, dp: int = 2) -> float:
    f = 10.0 ** dp
    return _dart_round_int(x * f) / f


control_transformer_va: list[float] = [25.0, 50.0, 75.0, 100.0, 150.0, 250.0, 500.0, 750.0, 1000.0]
controlTransformerVa = control_transformer_va

control_transformer_margin: float = 1.2
controlTransformerMargin: float = control_transformer_margin

control_fuse_ratings_a: list[float] = [0.5, 1.0, 1.6, 2.0, 4.0, 6.0, 10.0, 16.0]
controlFuseRatingsA = control_fuse_ratings_a

control_fuse_secondary_factor: float = 2.0
controlFuseSecondaryFactor: float = control_fuse_secondary_factor

pilot_device_sealed_va: float = 5.0
pilotDeviceSealedVa: float = pilot_device_sealed_va


@dataclass(frozen=True, init=False, slots=True)
class CoilBurden:
    """Contactor coil burden (230 VAC coil) — steady-state (sealed) and pickup (inrush) in VA."""
    sealed_va: float
    inrush_va: float

    def __init__(
        self,
        sealed_va: float | None = None,
        inrush_va: float | None = None,
        *,
        sealedVa: float | None = None,
        inrushVa: float | None = None,
    ) -> None:
        sv = sealedVa if sealedVa is not None else sealed_va
        iv = inrushVa if inrushVa is not None else inrush_va
        if sv is None or iv is None:
            raise TypeError("CoilBurden requires sealed_va and inrush_va")
        object.__setattr__(self, "sealed_va", float(sv))
        object.__setattr__(self, "inrush_va", float(iv))

    @property
    def sealedVa(self) -> float:
        return self.sealed_va

    @property
    def inrushVa(self) -> float:
        return self.inrush_va


def coil_burden_for_frame(ac3_a: float) -> CoilBurden:
    a = float(ac3_a)
    if a <= 12.0:
        return CoilBurden(sealed_va=4.0, inrush_va=20.0)
    if a <= 40.0:
        return CoilBurden(sealed_va=7.0, inrush_va=40.0)
    if a <= 115.0:
        return CoilBurden(sealed_va=10.0, inrush_va=65.0)
    return CoilBurden(sealed_va=16.0, inrush_va=110.0)


coilBurdenForFrame = coil_burden_for_frame


@dataclass(frozen=True, init=False, slots=True)
class ControlTransformerSelection:
    """The result of sizing a control transformer."""
    required_va: ApparentPower
    chosen_va: ApparentPower
    ok: bool

    def __init__(
        self,
        required_va: ApparentPower | None = None,
        chosen_va: ApparentPower | None = None,
        ok: bool | None = None,
        *,
        requiredVa: ApparentPower | None = None,
        chosenVa: ApparentPower | None = None,
    ) -> None:
        rv = requiredVa if requiredVa is not None else required_va
        cv = chosenVa if chosenVa is not None else chosen_va
        if rv is None or cv is None or ok is None:
            raise TypeError("ControlTransformerSelection missing required arguments")
        object.__setattr__(self, "required_va", rv)
        object.__setattr__(self, "chosen_va", cv)
        object.__setattr__(self, "ok", bool(ok))

    @property
    def requiredVa(self) -> ApparentPower:
        return self.required_va

    @property
    def chosenVa(self) -> ApparentPower:
        return self.chosen_va


def size_control_transformer(
    burdens: Sequence[CoilBurden],
    *,
    pilot_sealed_va: float = 0.0,
    pilotSealedVa: float | None = None,
) -> ControlTransformerSelection:
    psv = float(pilotSealedVa if pilotSealedVa is not None else pilot_sealed_va)
    sum_sealed = sum(b.sealed_va for b in burdens) + psv
    sum_inrush = sum(b.inrush_va for b in burdens)
    combined = math.sqrt(sum_sealed * sum_sealed + sum_inrush * sum_inrush)
    required = combined * control_transformer_margin

    chosen = control_transformer_va[-1]
    for va in control_transformer_va:
        if va >= required:
            chosen = va
            break

    return ControlTransformerSelection(
        required_va=ApparentPower(_round(required, 1)),
        chosen_va=ApparentPower(chosen),
        ok=chosen >= required,
    )


sizeControlTransformer = size_control_transformer


def select_control_fuse(secondary_flc: Current) -> Current:
    required = secondary_flc.amperes * control_fuse_secondary_factor
    chosen = control_fuse_ratings_a[-1]
    for a in control_fuse_ratings_a:
        if a >= required:
            chosen = a
            break
    return Current(chosen)


selectControlFuse = select_control_fuse
