"""Standard motor full-load current (FLC), IEC 60034-1 typical values at 400 V.

Ported verbatim from packages/mechx_engine/lib/electrical/control/motor_flc.dart.
"""
from __future__ import annotations

from ...units import Current, Voltage

# Typical 3-phase squirrel-cage motor FLC at 400 V, ascending by (kw, flc_a_400).
# VERIFY (secondarySource): IEC 60034-1 typical composite — confirm against motor nameplate.
_MOTOR_FLC_400V: tuple[tuple[float, float], ...] = (
    (0.37, 1.0),
    (0.55, 1.5),
    (0.75, 1.9),
    (1.1, 2.6),
    (1.5, 3.5),
    (2.2, 5.0),
    (3.0, 6.6),
    (4.0, 8.5),
    (5.5, 11.5),
    (7.5, 15.5),
    (11.0, 22.0),
    (15.0, 29.0),
    (18.5, 35.0),
    (22.0, 42.0),
    (30.0, 56.0),
    (37.0, 68.0),
    (45.0, 83.0),
    (55.0, 100.0),
    (75.0, 135.0),
    (90.0, 162.0),
    (110.0, 196.0),
    (132.0, 233.0),
    (160.0, 282.0),
    (200.0, 350.0),
    (250.0, 435.0),
    (280.0, 490.0),
    (315.0, 545.0),
)

k_motor_flc_table_top_kw: float = _MOTOR_FLC_400V[-1][0]
kMotorFlcTableTopKw: float = k_motor_flc_table_top_kw


def motor_flc_above_table(kw: float) -> bool:
    """True when kw lies above the 400 V FLC table (an extrapolated FLC)."""
    return float(kw) > _MOTOR_FLC_400V[-1][0] + 1e-9


motorFlcAboveTable = motor_flc_above_table

# Typical single-phase induction-motor eta * cos(phi) by rating (kw, eff_pf).
# VERIFY (secondarySource): conservative composite of capacitor-start/run motor data.
_MOTOR_1PH_EFF_PF: tuple[tuple[float, float], ...] = (
    (0.18, 0.5),
    (0.37, 0.54),
    (0.55, 0.57),
    (0.75, 0.6),
    (1.1, 0.62),
    (1.5, 0.65),
    (2.2, 0.68),
    (3.0, 0.7),
    (3.7, 0.72),
)


def motor_flc(kw: float, v: Voltage = Voltage(400.0)) -> Current:
    """Three-phase motor full-load current (A) for kw, interpolating IEC 60034-1 400 V table."""
    kw_f = float(kw)
    first_kw, first_flc = _MOTOR_FLC_400V[0]
    last_kw, last_flc = _MOTOR_FLC_400V[-1]

    if kw_f <= first_kw:
        flc_400 = first_flc
    elif kw_f >= last_kw:
        flc_400 = last_flc * kw_f / last_kw
    else:
        flc_400 = last_flc
        for i in range(len(_MOTOR_FLC_400V) - 1):
            lo_kw, lo_flc = _MOTOR_FLC_400V[i]
            hi_kw, hi_flc = _MOTOR_FLC_400V[i + 1]
            if lo_kw <= kw_f <= hi_kw:
                t = (kw_f - lo_kw) / (hi_kw - lo_kw)
                flc_400 = lo_flc + t * (hi_flc - lo_flc)
                break

    volts = v.volts if v.volts > 0.0 else 400.0
    return Current(flc_400 * (400.0 / volts))


motorFlc = motor_flc


def motor_flc_1ph(kw: float, v: Voltage = Voltage(230.0)) -> Current:
    """Single-phase motor full-load current (A): I = P_shaft / (V * eta * cos_phi)."""
    kw_f = float(kw)
    first_kw, first_ep = _MOTOR_1PH_EFF_PF[0]
    last_kw, last_ep = _MOTOR_1PH_EFF_PF[-1]

    if kw_f <= first_kw:
        eff_pf = first_ep
    elif kw_f >= last_kw:
        eff_pf = last_ep
    else:
        eff_pf = last_ep
        for i in range(len(_MOTOR_1PH_EFF_PF) - 1):
            lo_kw, lo_ep = _MOTOR_1PH_EFF_PF[i]
            hi_kw, hi_ep = _MOTOR_1PH_EFF_PF[i + 1]
            if lo_kw <= kw_f <= hi_kw:
                t = (kw_f - lo_kw) / (hi_kw - lo_kw)
                eff_pf = lo_ep + t * (hi_ep - lo_ep)
                break

    volts = v.volts if v.volts > 0.0 else 230.0
    return Current((kw_f * 1000.0) / (volts * eff_pf))


motorFlc1ph = motor_flc_1ph
