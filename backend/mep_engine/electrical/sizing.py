"""Tier-1 electrical sizing — load current, derating, voltage drop, breaker & cable sizing.

Ported verbatim from packages/mechx_engine/lib/electrical/sizing.dart.
"""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Any

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.puil import (
    BreakerCurve,
    CableInstallMethod,
    ConductorInsulation,
    ConductorMaterial,
    ElectricalStandardsProfile,
)
from ..units import Current, Length, Power, Voltage
from .load_kind import LoadKind, load_defaults
from .results import BreakerResult, CableResult, VoltageDropResult


def _dart_round(x: float) -> int:
    """Match Dart double.round() (ties round half away from zero)."""
    n = math.trunc(x)
    rem = x - n
    if x >= 0.0:
        return n + 1 if rem >= 0.5 else n
    return n - 1 if rem <= -0.5 else n


def _dart_fixed(val: float, decimals: int) -> str:
    """Match Dart double.toStringAsFixed(decimals) (half away from zero)."""
    vf = float(val)
    if not math.isfinite(vf):
        return "Infinity" if vf > 0 else ("-Infinity" if vf < 0 else "NaN")
    q = Decimal(10) ** -decimals if decimals > 0 else Decimal(1)
    s = str(Decimal(str(vf)).quantize(q, rounding=ROUND_HALF_UP))
    if s == "-0" or (s.startswith("-0.") and all(ch in "-0." for ch in s)):
        return s[1:] if vf >= 0 else s
    return s


def _fmt(v: float) -> str:
    """Format a float without trailing .0 for whole numbers (matching Dart _fmt)."""
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return str(int(_dart_round(vf)))
    return str(vf)


def round_to(x: float, dp: int = 2) -> float:
    """Round to dp decimal places (default 2), matching Dart roundTo."""
    f = float(10 ** dp)
    return _dart_round(x * f) / f


def interpolate_table(table: Mapping[float, float], x: float) -> float:
    """Linear interpolation over a float-keyed lookup table, clamped at the ends."""
    if not table:
        return 1.0
    keys = sorted(float(k) for k in table.keys())
    # Preserve lookup against original keys if int/float mixed
    val_by_f = {float(k): float(v) for k, v in table.items()}
    first = keys[0]
    last = keys[-1]
    if x <= first:
        return val_by_f[first]
    if x >= last:
        return val_by_f[last]
    for i in range(len(keys) - 1):
        lo = keys[i]
        hi = keys[i + 1]
        if lo <= x <= hi:
            ylo = val_by_f[lo]
            yhi = val_by_f[hi]
            t = (x - lo) / (hi - lo)
            return ylo + t * (yhi - ylo)
    return val_by_f[last]


# ── load current ────────────────────────────────────────────────────────────


@dual_kwargs
def load_current(
    *,
    power: Power,
    voltage: Voltage,
    cos_phi: float,
    three_phase: bool,
) -> Current:
    """Design current Ib from real power."""
    if voltage.volts <= 0.0 or cos_phi <= 0.0:
        return Current(0.0)
    denom = (
        math.sqrt(3.0) * voltage.volts * cos_phi
        if three_phase
        else voltage.volts * cos_phi
    )
    return Current(power.watts / denom)


# ── derating ────────────────────────────────────────────────────────────────


@dual_kwargs
def ambient_factor(
    profile: ElectricalStandardsProfile,
    temp_c: float,
    *,
    insulation: ConductorInsulation = ConductorInsulation.pvc,
) -> float:
    """Ambient air-temperature correction factor (interpolated), per insulation."""
    return interpolate_table(profile.ambient_temp_factors(insulation), temp_c)


def grouping_factor(profile: ElectricalStandardsProfile, count: int) -> float:
    """Grouping (bunching) correction factor for count grouped circuits (step lookup)."""
    table = profile.grouping_factors
    n = max(1, int(count))
    keys = sorted(table.keys())
    for k in keys:
        if k >= n:
            return float(table[k])
    return float(table[keys[-1]])


@dual_kwargs
def soil_thermal_factor(
    profile: ElectricalStandardsProfile,
    method: CableInstallMethod,
    soil_thermal_resistivity_km_w: float | None,
) -> float:
    """Soil thermal-resistivity correction — buried runs only."""
    if method != CableInstallMethod.buried or soil_thermal_resistivity_km_w is None:
        return 1.0
    return interpolate_table(
        profile.soil_thermal_resistivity_factors,
        soil_thermal_resistivity_km_w,
    )


@dual_kwargs
def derating_factor(
    profile: ElectricalStandardsProfile,
    *,
    ambient_c: float,
    grouping_count: int,
    method: CableInstallMethod,
    insulation: ConductorInsulation = ConductorInsulation.pvc,
    soil_thermal_resistivity_km_w: float | None = None,
    ground_temp_c: float | None = None,
    depth_m: float | None = None,
) -> float:
    """Combined derating factor = temperature x grouping x soil (buried only)."""
    if method == CableInstallMethod.buried:
        gt = ground_temp_c if ground_temp_c is not None else 20.0
        dp = depth_m if depth_m is not None else 0.5
        temp_factor = (
            interpolate_table(profile.ground_temp_factors(insulation), gt)
            * interpolate_table(profile.depth_of_laying_factors, dp)
        )
    else:
        temp_factor = ambient_factor(profile, ambient_c, insulation=insulation)
    return (
        temp_factor
        * grouping_factor(profile, grouping_count)
        * soil_thermal_factor(profile, method, soil_thermal_resistivity_km_w)
    )


# ── voltage drop ────────────────────────────────────────────────────────────


@dual_kwargs
def voltage_drop(
    profile: ElectricalStandardsProfile,
    *,
    current: Current,
    length: Length,
    csa_mm2: float,
    cos_phi: float,
    three_phase: bool,
    voltage: Voltage,
    is_lighting: bool,
    is_branch: bool = False,
    material: ConductorMaterial = ConductorMaterial.copper,
) -> VoltageDropResult:
    """Voltage drop over a cable run."""
    r_per_m = profile.conductor_resistance_ohm_per_km(csa_mm2, material=material) / 1000.0
    x_per_m = profile.conductor_reactance_ohm_per_km / 1000.0
    sin_phi = math.sqrt(max(0.0, 1.0 - cos_phi * cos_phi))
    factor = math.sqrt(3.0) if three_phase else 2.0

    drop_v = (
        factor
        * current.amperes
        * length.meters
        * (r_per_m * cos_phi + x_per_m * sin_phi)
    )
    drop_percent = (drop_v / voltage.volts) * 100.0 if voltage.volts > 0.0 else 0.0
    branch_sv = getattr(profile, "max_voltage_drop_branch", None)
    if is_lighting:
        lim_sv = profile.max_voltage_drop_lighting
    elif is_branch and branch_sv is not None:
        lim_sv = branch_sv
    else:
        lim_sv = profile.max_voltage_drop_general
    limit_percent = round_to(float(lim_sv.value) * 100.0, 2)

    return VoltageDropResult(
        drop_v=round_to(drop_v, 2),
        drop_percent=round_to(drop_percent, 2),
        limit_percent=limit_percent,
        within_limit=drop_percent <= limit_percent + 1e-9,
    )


# ── breaker selection ───────────────────────────────────────────────────────


def breaker_curve_for(kind: LoadKind, starter: Any = None) -> BreakerCurve:
    """Round 57 — the trip curve of a way's breaker."""
    lk = LoadKind(kind)
    d = load_defaults[lk]
    if not d.motor_like:
        return d.curve
    if starter is None:
        return d.curve
    st_val = str(getattr(starter, "value", starter))
    if st_val in ("vfd", "softStarter", "starDelta"):
        return BreakerCurve.c
    return d.curve


@dual_kwargs
def select_breaker(
    profile: ElectricalStandardsProfile,
    *,
    design_current: Current,
    load_kind: LoadKind,
    max_rating_a: Current | None = None,
    override_a: Current | None = None,
    min_rating_a: float | None = None,
    starter_type: Any = None,
) -> BreakerResult:
    """Smallest standard breaker rating that carries the design current (Ib <= In)."""
    lk = LoadKind(load_kind)
    curve = breaker_curve_for(lk, starter_type)

    if override_a is not None and override_a.amperes > 0.0:
        return BreakerResult(
            rating_a=override_a,
            device_class=profile.breaker_class_for(override_a.amperes),
            curve=curve,
            overridden=True,
        )

    ratings = profile.standard_breaker_ratings_a
    chosen = float(ratings[-1])
    for r in ratings:
        if r >= design_current.amperes:
            chosen = float(r)
            break

    # Coordination floor
    if min_rating_a is not None and chosen + 1e-9 < min_rating_a:
        chosen = float(ratings[-1])
        for r in ratings:
            if r + 1e-9 >= min_rating_a:
                chosen = float(r)
                break

    # Conductor-protection CAP — applied last so it beats the floor above.
    if max_rating_a is not None and chosen > max_rating_a.amperes:
        for r in reversed(ratings):
            if r <= max_rating_a.amperes:
                chosen = float(r)
                break

    return BreakerResult(
        rating_a=Current(chosen),
        device_class=profile.breaker_class_for(chosen),
        curve=curve,
    )


# ── cable sizing (the integrator) ───────────────────────────────────────────


@dual_dataclass
class CableVoltageDropConstraint:
    """Optional voltage-drop constraint for size_cable."""
    length: Length
    cos_phi: float
    three_phase: bool
    voltage: Voltage
    is_lighting: bool
    limit_percent: float | None = None
    is_branch: bool = False


@dual_kwargs
def size_cable(
    profile: ElectricalStandardsProfile,
    *,
    design_current: Current,
    breaker_rating: Current,
    derating_factor: float,
    min_section_mm2: float,
    insulation: ConductorInsulation = ConductorInsulation.pvc,
    material: ConductorMaterial = ConductorMaterial.copper,
    method: CableInstallMethod = CableInstallMethod.conduit,
    three_phase: bool = False,
    vd: CableVoltageDropConstraint | None = None,
    grouping_count: int = 1,
    iz_required_min_a: float = 0.0,
) -> CableResult:
    """Smallest standard section whose derated ampacity satisfies Iz >= In and Iz >= factor*Ib."""

    def kha(section: float) -> float:
        return profile.ampacity(
            section,
            insulation=insulation,
            material=material,
            method=method,
        ).amperes

    min_by_material = (
        max(min_section_mm2, profile.aluminium_min_section_mm2)
        if material == ConductorMaterial.aluminum
        else min_section_mm2
    )
    factor = profile.continuous_load_factor.value
    iz_required = max(breaker_rating.amperes, factor * design_current.amperes)
    iz_select = max(iz_required, iz_required_min_a)
    df = derating_factor if derating_factor > 0.0 else 1.0
    parallel_max_runs = 4
    parallel_min_section = 50.0
    g = max(1, int(grouping_count))

    def df_for(runs: int) -> float:
        if runs <= 1:
            return df
        return df * grouping_factor(profile, g * runs) / grouping_factor(profile, g)

    def vd_ok(section: float, runs: int) -> bool:
        if vd is None:
            return True
        r = voltage_drop(
            profile,
            current=Current(design_current.amperes / runs),
            length=vd.length,
            csa_mm2=section,
            cos_phi=vd.cos_phi,
            three_phase=vd.three_phase,
            voltage=vd.voltage,
            is_lighting=vd.is_lighting,
            is_branch=vd.is_branch,
            material=material,
        )
        lim = vd.limit_percent
        return r.within_limit if lim is None else (r.drop_percent <= lim + 1e-9)

    ampacity_rule_base = (
        f"Iz {{iz}}A >= max(In {_fmt(breaker_rating.amperes)}A, "
        f"{_fmt(factor)}*Ib {_fmt(round_to(factor * design_current.amperes, 1))}A)"
    )

    any_ampacity_reached = False
    for runs in range(1, parallel_max_runs + 1):
        min_sec = min_by_material if runs == 1 else max(min_by_material, parallel_min_section)
        iz_required_per_run = iz_select / runs
        df_run = df_for(runs)
        ampacity_min_section: float | None = None

        for section in profile.standard_sections_mm2:
            sec = float(section)
            if sec < min_sec:
                continue
            derated_run = kha(sec) * df_run
            if derated_run < iz_required_per_run:
                continue
            if ampacity_min_section is None:
                ampacity_min_section = sec
            any_ampacity_reached = True
            if not vd_ok(sec, runs):
                continue

            vd_driven = sec > ampacity_min_section
            total_iz = round_to(derated_run * runs, 1)
            rule = ampacity_rule_base.replace("{iz}", _fmt(total_iz), 1)
            prefix = f"{runs}× parallel runs — " if runs > 1 else ""
            lim_str = "3" if (vd is not None and vd.is_lighting) else "5"
            body = f"{rule}; upsized to hold Vd <= {lim_str}%" if vd_driven else rule
            return CableResult(
                csa_mm2=sec,
                base_kha=Current(kha(sec)),
                derated_iz=Current(total_iz),
                derating_factor=round_to(df_run, 3),
                runs_per_phase=runs if runs > 1 else None,
                vd_driven=vd_driven,
                applied_rule=prefix + body,
                iz_required=Current(iz_required),
                iz_basis_current=design_current,
                continuous_load_factor=factor,
            )

    largest = float(profile.standard_sections_mm2[-1])
    ampacity_impossible = not any_ampacity_reached
    return CableResult(
        csa_mm2=largest,
        base_kha=Current(kha(largest)),
        derated_iz=Current(
            round_to(kha(largest) * df_for(parallel_max_runs) * parallel_max_runs, 1)
        ),
        derating_factor=round_to(df_for(parallel_max_runs), 3),
        runs_per_phase=parallel_max_runs,
        vd_driven=not ampacity_impossible,
        ampacity_reached=not ampacity_impossible,
        iz_required=Current(iz_required),
        iz_basis_current=design_current,
        continuous_load_factor=factor,
        applied_rule=(
            f"exceeds-range: {parallel_max_runs}× largest standard section still below required Iz"
            if ampacity_impossible
            else "voltage-drop-exceeds-range: largest standard section still over the Vd limit"
        ),
    )


export_camel_aliases(globals())
