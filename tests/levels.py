"""How much a passing test proves.

L0  Rules and calculations on their own, and checks of the files.
L1  Parts working together, with labelled stand-ins for everything outside: prices, brokers, AI models, clocks.
L2  A provider's practice or sandbox account.
L3  Real outside services, reading only: ``python scripts/check_sources.py``.
L4  A real order with real money.

Every automated test is L0 or L1. A stand-in shows that our side is right; it says nothing about the real service.
"""

from __future__ import annotations

MEANING = {
    "L0": "Rules and calculations on their own, and checks of the files",
    "L1": "Parts working together, with stand-ins for everything outside",
    "L2": "A provider's practice or sandbox account",
    "L3": "Real outside services, reading only",
    "L4": "Real orders with real money",
}

_ALONE = {"agents", "quant", "release", "risk", "security", "strategy"}
#: Files of those folders that start the whole application or a database.
_TOGETHER = {
    "agents/test_runner", "agents/test_supervisor", "release/test_journey", "release/test_web_and_scanner",
}  # fmt: skip


def level(file: str) -> str:
    """The level of a test file, named like ``tests/api/test_accounts_api.py`` or ``tests.api.test_accounts_api``."""
    parts = file.replace("\\", "/").removesuffix(".py").replace(".", "/").split("/")
    place = parts[parts.index("tests") + 1 :]
    return "L0" if place[0] in _ALONE and "/".join(place[:2]) not in _TOGETHER else "L1"
