"""Six-digit codes from an authenticator app (RFC 6238), used as a second step before sensitive changes.

The settings are the ones every authenticator app assumes: SHA-1, six digits, and a new code every 30 seconds.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import datetime
from urllib.parse import quote, urlencode

STEP_SECONDS = 30
DIGITS = 6
#: Clocks differ a little, so the code before and the code after the current one are accepted too.
_TOLERANCE = 1


def new_secret() -> bytes:
    return secrets.token_bytes(20)


def secret_text(secret: bytes) -> str:
    """The form a person types into an app that cannot scan a picture."""
    return base64.b32encode(secret).decode("ascii").rstrip("=")


def code_at(secret: bytes, step: int) -> str:
    # The standard fixes SHA-1 here. HMAC does not depend on its broken collision resistance.
    mac = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def matching_step(secret: bytes, code: str, now: datetime, after: int = 0) -> int | None:
    """The time step a code belongs to, or ``None`` when it is wrong, old, or was used before.

    ``after`` is the step of the last code that worked. Nothing up to it is accepted again.
    """
    digits = "".join(code.split())
    current = int(now.timestamp()) // STEP_SECONDS
    found: int | None = None
    if len(digits) != DIGITS or not digits.isascii() or not digits.isdigit():
        return None
    for step in range(current - _TOLERANCE, current + _TOLERANCE + 1):
        # Every step is compared, so the time taken says nothing about which one matched.
        if hmac.compare_digest(code_at(secret, step), digits) and step > after:
            found = step
    return found


def setup_address(secret: bytes, account: str, issuer: str) -> str:
    """What the picture for the authenticator app says."""
    query = urlencode({"secret": secret_text(secret), "issuer": issuer, "digits": DIGITS, "period": STEP_SECONDS})
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?{query}"
