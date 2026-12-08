"""Client-facing Indonesian & SI engineering number formatters.

Ported verbatim from packages/mechx_engine/lib/report/number_format.dart.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import math
import re

from ..sizing._types import dual_kwargs, export_camel_aliases

k_non_finite_number: str = "-"
kNonFiniteNumber: str = k_non_finite_number

k_auto_mark: str = "(auto)"
kAutoMark: str = k_auto_mark

k_auto_mark_meaning: str = "Sized by the app from daily demand; not entered"
kAutoMarkMeaning: str = k_auto_mark_meaning

_NON_ZERO_DIGIT_RE = re.compile(r"[1-9]")
_TRAILING_ZEROS_RE = re.compile(r"0+$")


def dart_round(x: float) -> int:
    """Match Dart double.round() (ties round half away from zero)."""
    n = math.trunc(x)
    rem = x - n
    if x >= 0.0:
        return n + 1 if rem >= 0.5 else n
    return n - 1 if rem <= -0.5 else n


def dart_fixed(val: float, decimals: int) -> str:
    """Match Dart double.toStringAsFixed(decimals) (half away from zero)."""
    if not math.isfinite(val):
        return k_non_finite_number
    q = Decimal(10) ** -decimals if decimals > 0 else Decimal(1)
    return str(Decimal(str(float(val))).quantize(q, rounding=ROUND_HALF_UP))


@dual_kwargs
def group_thousands(v: int | float, *, separator: str = ".") -> str:
    """Group the integer part of v into thousands with separator (default '.')."""
    if isinstance(v, float) and not math.isfinite(v):
        return k_non_finite_number
    n = v if isinstance(v, int) and not isinstance(v, bool) else dart_round(float(v))
    neg = n < 0
    digits = str(abs(n))
    parts: list[str] = []
    length = len(digits)
    for i, ch in enumerate(digits):
        if i > 0 and (length - i) % 3 == 0:
            parts.append(separator)
        parts.append(ch)
    body = "".join(parts)
    return f"-{body}" if neg else body


@dual_kwargs
def money(
    v: int | float,
    *,
    dp: int = 0,
    group_separator: str = ".",
    decimal_separator: str = ",",
) -> str:
    """Client-facing money figure with thousands grouping and fixed dp decimals."""
    if isinstance(v, float) and not math.isfinite(v):
        return k_non_finite_number
    fixed = dart_fixed(float(v), dp)
    signed = fixed.startswith("-")
    abs_str = fixed[1:] if signed else fixed
    neg = signed and (_NON_ZERO_DIGIT_RE.search(abs_str) is not None)
    dot = abs_str.find(".")
    int_digits = abs_str if dot < 0 else abs_str[:dot]
    frac = "" if dot < 0 else abs_str[dot + 1 :]
    grouped = group_thousands(int(int_digits), separator=group_separator)
    body = grouped if not frac else f"{grouped}{decimal_separator}{frac}"
    return f"-{body}" if neg else body


@dual_kwargs
def quantity(
    v: int | float,
    *,
    group_separator: str = ".",
    decimal_separator: str = ",",
) -> str:
    """Client-facing quantity in the same separator convention as money()."""
    if isinstance(v, float) and not math.isfinite(v):
        return k_non_finite_number
    vf = float(v)
    if vf == float(dart_round(vf)):
        return group_thousands(vf, separator=group_separator)
    s = money(
        vf,
        dp=2,
        group_separator=group_separator,
        decimal_separator=decimal_separator,
    )
    while decimal_separator in s and s.endswith("0"):
        s = s[:-1]
    if s.endswith(decimal_separator):
        s = s[:-len(decimal_separator)]
    return s


def signed_elevation_text(meters: float) -> str:
    """Signed elevation figure with 2 decimals (+4.00, -3.20, +0.00)."""
    if not math.isfinite(meters):
        return k_non_finite_number
    s = dart_fixed(abs(meters), 2)
    return f"-{s}" if (meters < 0 and s != "0.00") else f"+{s}"


def format_tank_capacity(litres: float) -> str:
    """Format tank capacity: whole L below 1000 L, else m3 up to 3 decimals."""
    if not math.isfinite(litres):
        return k_non_finite_number
    if dart_round(litres) < 1000:
        return f"{dart_round(litres)} L"
    s = dart_fixed(litres / 1000.0, 3)
    if "." in s:
        s = _TRAILING_ZEROS_RE.sub("", s)
        if s.endswith("."):
            s = s[:-1]
    return f"{s} m3"


def format_pump_head(meters: float) -> str:
    """Format pump head: 2 dp below 1 m, 1 dp from 1 m up (no unit)."""
    if not math.isfinite(meters):
        return k_non_finite_number
    return dart_fixed(meters, 2 if abs(meters) < 1.0 else 1)


export_camel_aliases(globals())
