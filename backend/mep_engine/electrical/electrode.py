"""Earth-electrode (grounding-electrode) array design (A8 advanced pass).

Ported verbatim from packages/mechx_engine/lib/electrical/electrode.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterator, Sequence

from ..units import Resistance


def _dart_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0.0 else -math.floor(-x + 0.5)


def _round(v: float, dp: int) -> float:
    f = 10.0 ** dp
    return _dart_round_int(v * f) / f


def _num(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == math.trunc(vf):
        return str(int(vf))
    return str(vf)


default_rod_length_m: float = 3.0
defaultRodLengthM: float = default_rod_length_m

default_rod_diameter_mm: float = 16.0
defaultRodDiameterMm: float = default_rod_diameter_mm

target_electrode_ohm: float = 5.0
targetElectrodeOhm: float = target_electrode_ohm

max_electrode_rods: int = 100
maxElectrodeRods: int = max_electrode_rods


@dataclass(frozen=True, slots=True)
class Bs7430LambdaRow:
    """Named record ({int count, double lambda}) in bs7430InLineLambda."""
    count: int
    lambda_: float

    @property
    def lambda_factor(self) -> float:
        return self.lambda_

    def __getattr__(self, name: str) -> float:
        if name == "lambda":
            return self.lambda_
        raise AttributeError(name)

    def __iter__(self) -> Iterator[int | float]:
        yield self.count
        yield self.lambda_


bs7430_in_line_lambda: list[Bs7430LambdaRow] = [
    Bs7430LambdaRow(2, 1.00),
    Bs7430LambdaRow(3, 1.66),
    Bs7430LambdaRow(4, 2.15),
    Bs7430LambdaRow(5, 2.54),
    Bs7430LambdaRow(6, 2.87),
    Bs7430LambdaRow(7, 3.15),
    Bs7430LambdaRow(8, 3.39),
    Bs7430LambdaRow(9, 3.61),
    Bs7430LambdaRow(10, 3.81),
]
bs7430InLineLambda = bs7430_in_line_lambda


def bs7430_lambda(count: int) -> float:
    """BS 7430 in-line mutual-resistance factor lambda(n) for n rods in line."""
    n = int(count)
    if n <= 1:
        return 0.0
    for row in bs7430_in_line_lambda:
        if row.count == n:
            return row.lambda_
    total = 0.0
    for k in range(1, n):
        total += (n - k) / k
    return 2.0 * total / n


bs7430Lambda = bs7430_lambda


def utilisation_factor(count: int, *, alpha: float) -> float:
    """Utilisation (combining) factor eta = 1 / (1 + lambda(n) * alpha)."""
    n = int(count)
    if n <= 1:
        return 1.0
    return 1.0 / (1.0 + bs7430_lambda(n) * float(alpha))


utilisationFactor = utilisation_factor


def single_rod_resistance(rho: float, length_m: float, dia_mm: float) -> float:
    """Resistance of a single driven vertical rod to earth (Dwight / IEEE 142)."""
    l_m = max(float(length_m), 0.1)
    d_m = max(float(dia_mm), 1.0) / 1000.0
    return (float(rho) / (2.0 * math.pi * l_m)) * (math.log((8.0 * l_m) / d_m) - 1.0)


singleRodResistance = single_rod_resistance


@dataclass(frozen=True, init=False, slots=True)
class ElectrodeDesign:
    """Result of an earth-electrode array design."""
    single_rod: Resistance
    rod_count: int
    achieved: Resistance
    rod_length_m: float
    rod_diameter_mm: float
    spacing_m: float
    soil_resistivity_ohm_m: float
    target_ohm: float
    meets_target: bool
    note: str
    verify_items: list[str]

    def __init__(
        self,
        single_rod: Resistance | None = None,
        rod_count: int | None = None,
        achieved: Resistance | None = None,
        rod_length_m: float | None = None,
        rod_diameter_mm: float | None = None,
        spacing_m: float | None = None,
        soil_resistivity_ohm_m: float | None = None,
        target_ohm: float | None = None,
        meets_target: bool | None = None,
        note: str = "",
        verify_items: Sequence[str] | None = None,
        *,
        singleRod: Resistance | None = None,
        rodCount: int | None = None,
        rodLengthM: float | None = None,
        rodDiameterMm: float | None = None,
        spacingM: float | None = None,
        soilResistivityOhmM: float | None = None,
        targetOhm: float | None = None,
        meetsTarget: bool | None = None,
        verifyItems: Sequence[str] | None = None,
    ) -> None:
        sr = singleRod if singleRod is not None else single_rod
        rc = rodCount if rodCount is not None else rod_count
        rl = rodLengthM if rodLengthM is not None else rod_length_m
        rd = rodDiameterMm if rodDiameterMm is not None else rod_diameter_mm
        sp = spacingM if spacingM is not None else spacing_m
        sro = soilResistivityOhmM if soilResistivityOhmM is not None else soil_resistivity_ohm_m
        to = targetOhm if targetOhm is not None else target_ohm
        mt = meetsTarget if meetsTarget is not None else meets_target
        vi = verifyItems if verifyItems is not None else (verify_items if verify_items is not None else ())
        if sr is None or rc is None or achieved is None or rl is None or rd is None or sp is None or sro is None or to is None or mt is None:
            raise TypeError("ElectrodeDesign missing required arguments")
        object.__setattr__(self, "single_rod", sr)
        object.__setattr__(self, "rod_count", int(rc))
        object.__setattr__(self, "achieved", achieved)
        object.__setattr__(self, "rod_length_m", float(rl))
        object.__setattr__(self, "rod_diameter_mm", float(rd))
        object.__setattr__(self, "spacing_m", float(sp))
        object.__setattr__(self, "soil_resistivity_ohm_m", float(sro))
        object.__setattr__(self, "target_ohm", float(to))
        object.__setattr__(self, "meets_target", bool(mt))
        object.__setattr__(self, "note", str(note))
        object.__setattr__(self, "verify_items", [str(v) for v in vi])

    @property
    def singleRod(self) -> Resistance:
        return self.single_rod

    @property
    def rodCount(self) -> int:
        return self.rod_count

    @property
    def rodLengthM(self) -> float:
        return self.rod_length_m

    @property
    def rodDiameterMm(self) -> float:
        return self.rod_diameter_mm

    @property
    def spacingM(self) -> float:
        return self.spacing_m

    @property
    def soilResistivityOhmM(self) -> float:
        return self.soil_resistivity_ohm_m

    @property
    def targetOhm(self) -> float:
        return self.target_ohm

    @property
    def meetsTarget(self) -> bool:
        return self.meets_target

    @property
    def verifyItems(self) -> list[str]:
        return self.verify_items


def design_electrode(
    *,
    soil_resistivity_ohm_m: float | None = None,
    target_ohm: float = target_electrode_ohm,
    rod_length_m: float = default_rod_length_m,
    rod_diameter_mm: float = default_rod_diameter_mm,
    spacing_m: float | None = None,
    soilResistivityOhmM: float | None = None,
    targetOhm: float | None = None,
    rodLengthM: float | None = None,
    rodDiameterMm: float | None = None,
    spacingM: float | None = None,
) -> ElectrodeDesign:
    """Design an earth-electrode array to reach target_ohm."""
    rho_raw = soilResistivityOhmM if soilResistivityOhmM is not None else soil_resistivity_ohm_m
    if rho_raw is None:
        raise TypeError("design_electrode requires soil_resistivity_ohm_m")

    rho = float(rho_raw)
    t_ohm = float(targetOhm if targetOhm is not None else target_ohm)
    r_len = float(rodLengthM if rodLengthM is not None else rod_length_m)
    r_dia = float(rodDiameterMm if rodDiameterMm is not None else rod_diameter_mm)
    sp_raw = spacingM if spacingM is not None else spacing_m
    spacing = float(sp_raw) if sp_raw is not None else r_len

    single_rod_ohm = single_rod_resistance(rho, r_len, r_dia)
    alpha = (
        rho / (2.0 * math.pi * single_rod_ohm * spacing)
        if (single_rod_ohm > 0.0 and math.isfinite(single_rod_ohm) and spacing > 0.0)
        else 0.0
    )

    rod_count = max_electrode_rods
    if math.isfinite(single_rod_ohm):
        for n in range(1, max_electrode_rods + 1):
            if single_rod_ohm / (n * utilisation_factor(n, alpha=alpha)) <= t_ohm:
                rod_count = n
                break
    else:
        rod_count = 1

    eta = utilisation_factor(rod_count, alpha=alpha)
    achieved_ohm = single_rod_ohm / (rod_count * eta)
    meets_target = achieved_ohm <= t_ohm

    r1 = _round(single_rod_ohm, 2)
    rn = _round(achieved_ohm, 2)
    tail = (
        f" (<= {_num(t_ohm)} ohm target)."
        if meets_target
        else f" (above {_num(t_ohm)} ohm target; survey soil / extend array)."
    )
    if rod_count == 1:
        note = (
            f"1 rod of {_num(r_len)} m x {_num(r_dia)} mm in "
            f"{_num(rho)} ohm-m soil -> {rn} ohm{tail}"
        )
    else:
        note = (
            f"{rod_count} rods of {_num(r_len)} m, spaced {_num(spacing)} m, in "
            f"parallel (single rod {r1} ohm) -> {rn} ohm{tail}"
        )

    return ElectrodeDesign(
        single_rod=Resistance(single_rod_ohm),
        rod_count=rod_count,
        achieved=Resistance(achieved_ohm),
        rod_length_m=r_len,
        rod_diameter_mm=r_dia,
        spacing_m=spacing,
        soil_resistivity_ohm_m=rho,
        target_ohm=t_ohm,
        meets_target=meets_target,
        note=note,
        verify_items=[
            "Earth-electrode sizing uses the Dwight single-rod formula (IEEE Std 142, "
            "American) and the BS 7430 in-line mutual-resistance method "
            "(R_n = R1(1 + lambda*alpha)/n, British); the 5 ohm "
            "target mirrors PUIL 2011 §3 (secondarySource). First-pass estimate - "
            "the achieved resistance is dominated by the true site soil "
            "resistivity; confirm with a Wenner four-pole survey."
        ],
    )


designElectrode = design_electrode
