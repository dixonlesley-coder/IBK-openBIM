"""Decimal arithmetic for ledgers only. Legacy price_model stays float-based."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CENT = Decimal("0.01")
ZERO = Decimal("0")


def decimal(value, *, negative=True):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Money and quantities must be numbers") from exc
    if not result.is_finite() or abs(result) > Decimal("1e12") or (not negative and result < ZERO):
        raise ValueError("Money and quantities must be finite, within 1e12, and non-negative where required")
    return result


def money(value):
    return decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def text(value):
    return format(money(value), ".2f")


def extension(qty, unit_cost):
    return money(decimal(qty) * decimal(unit_cost, negative=False))


SUPPORTED_CURRENCIES = ("USD", "IDR")


def _group_thousands(int_digits: str, sep: str) -> str:
    parts = []
    n = len(int_digits)
    for i, ch in enumerate(int_digits):
        if i > 0 and (n - i) % 3 == 0:
            parts.append(sep)
        parts.append(ch)
    return "".join(parts)


def format_currency(amount, currency: str = "USD", *, decimals: int | None = None) -> str:
    """Format a monetary amount in USD ($1,234.56) or IDR (Rp 1.234.567 / Rp 3.703,68)."""
    code = str(currency or "USD").strip().upper()
    if code not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported currency: {currency!r}")
    if decimals is not None and (isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0 or decimals > 6):
        raise ValueError("decimals must be an integer between 0 and 6")

    raw = decimal(amount)

    if code == "USD":
        dp = 2 if decimals is None else decimals
        q = Decimal(10) ** -dp if dp > 0 else Decimal("1")
        rounded = raw.quantize(q, rounding=ROUND_HALF_UP)
        neg = rounded < ZERO
        abs_str = format(abs(rounded), f".{dp}f")
        if "." in abs_str:
            int_part, frac_part = abs_str.split(".", 1)
            body = f"{_group_thousands(int_part, ',')}.{frac_part}"
        else:
            body = _group_thousands(abs_str, ",")
        return f"-${body}" if neg else f"${body}"

    # IDR: dot thousands separator, comma decimal separator.
    # Default: whole integer when quantized to 2dp has .00, else 2dp.
    if decimals is None:
        q2 = raw.quantize(CENT, rounding=ROUND_HALF_UP)
        dp = 0 if q2 == q2.to_integral_value() else 2
    else:
        dp = decimals
    q = Decimal(10) ** -dp if dp > 0 else Decimal("1")
    rounded = raw.quantize(q, rounding=ROUND_HALF_UP)
    neg = rounded < ZERO
    abs_str = format(abs(rounded), f".{dp}f")
    if "." in abs_str:
        int_part, frac_part = abs_str.split(".", 1)
        body = f"{_group_thousands(int_part, '.')},{frac_part}"
    else:
        body = _group_thousands(abs_str, ".")
    return f"-Rp {body}" if neg else f"Rp {body}"

