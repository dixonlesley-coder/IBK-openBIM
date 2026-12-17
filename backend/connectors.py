"""Which AI connectors may drive this app over MCP.

Every MCP call names its connector in the ``X-OTP-Connector`` header ("name/version"). The app answers:
- the official OpenTakeoff connector (``opentakeoff-mcp``): allowed;
- anything else: refused.
"""
from __future__ import annotations

import os

HEADER = "x-otp-connector"
OFFICIAL = frozenset({"opentakeoff-mcp"})
PREFIX = "connector:"


def name_of(header_value: str | None) -> str:
    """'opentakeoff-mcp/0.10.0' -> 'opentakeoff-mcp' (lowercase); '' when missing."""
    return (header_value or "").strip().split("/", 1)[0].strip().lower()


def approved() -> set[str]:
    """Approved MCP connector names."""
    return set(OFFICIAL)


def refusal(header_value: str | None) -> str | None:
    """None when the connector may drive the app, else the sentence to answer with."""
    name = name_of(header_value)
    if not name:
        return ("This AI connector doesn't say which connector it is. Use the OpenTakeoff connector "
                "(Settings → Account & AI → Connect your own AI agent).")
    if name in OFFICIAL or name in approved():
        return None
    return (f"The \"{name}\" connector isn't approved for OpenTakeoff yet. Use the OpenTakeoff connector "
            "(Settings → Account & AI → Connect your own AI agent).")


GOOGLE_SIGN_IN = "Sign in to Google to connect an AI agent: Settings → Account & AI → Sign in."
SIGN_IN = GOOGLE_SIGN_IN


def account_refusal() -> str | None:
    """None when MCP access is permitted, else a clear sign-in prompt."""
    import google_ai_account
    require = os.getenv("OTP_REQUIRE_SIGN_IN", "").strip().lower() in ("1", "true", "yes", "on")
    if require and not google_ai_account.signed_in():
        return GOOGLE_SIGN_IN
    return None
