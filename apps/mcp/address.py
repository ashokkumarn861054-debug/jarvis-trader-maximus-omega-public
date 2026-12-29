"""Where the application may be, so that a key never travels unencrypted to another computer."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from core.exceptions import ConfigurationError


def is_this_computer(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return bool((mapped or address).is_loopback)


def check_address(url: str) -> str:
    """The key goes to this address, so off this computer it must be encrypted."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.query or parts.fragment:
        raise ConfigurationError("JARVIS_MCP_URL must be an address such as http://127.0.0.1:8000.")
    if parts.scheme == "http" and not is_this_computer(host):
        raise ConfigurationError("JARVIS_MCP_URL must begin with https:// unless the application is on this computer.")
    return url.rstrip("/")
