"""Whether the application, or another program, already answers on a port of this computer."""

from __future__ import annotations

import json
import socket
import urllib.request
from typing import Literal

#: The addresses asked are this application's own, so a proxy has no part in it.
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def who_answers(host: str, port: int) -> Literal["nobody", "apex", "another program"]:
    """What already uses the port, so that opening the application twice does not end in an error."""
    try:
        socket.create_connection((host, port), timeout=1.0).close()
    except OSError:
        return "nobody"
    try:
        with DIRECT.open(f"http://{host}:{port}/api/v1/ready", timeout=5.0) as answer:  # nosec B310
            found = json.load(answer)
    except (OSError, ValueError):
        return "another program"
    return "apex" if isinstance(found, dict) and {"ready", "version"} <= set(found) else "another program"
