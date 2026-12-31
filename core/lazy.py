"""Large packages that are loaded when they are first needed.

A server that only shows prices then needs neither the learning library nor the software of an AI provider that has no
key. That is about 150 MB and more than a second of the start, which counts on a small computer.
"""

from __future__ import annotations

import importlib
import threading
from typing import Any

_LOADED: dict[str, Any] = {}
_ONE_AT_A_TIME = threading.RLock()


def load(name: str) -> Any:
    """The package or module with this name.

    One thread loads at a time. The parts of a large package import each other, and two threads that load two parts at
    once can see one that is only half there.
    """
    module = _LOADED.get(name)
    if module is None:
        with _ONE_AT_A_TIME:
            module = _LOADED[name] = importlib.import_module(name)
    return module
