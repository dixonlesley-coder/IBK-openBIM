"""The cipher for what this app keeps sealed at rest under the workspace: ``OTP_SECRET_KEY`` derives the key.

The app stores no API keys of any kind. The Google / Claude AI sign-in keeps its own encrypted session
(google_ai_account.py). Mailbox OAuth tokens for Gmail/Outlook connect are sealed with this cipher
(mailboxes/tokens.py). A person's own AI subscription reaches the app only through the MCP server.
"""
from __future__ import annotations

import base64
import hashlib
import os


def _fernet():
    from cryptography.fernet import Fernet
    secret = os.getenv("OTP_SECRET_KEY", "").strip()
    if not secret:
        raise RuntimeError("OTP_SECRET_KEY is not set")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))
