"""Lets the tests be divided over several processes: ``pytest --part 1/4`` runs the first of four parts.

The parts together are every test, once. ``scripts/verify.py`` runs them at the same time and checks the sum.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

import pytest

from tests.levels import level

#: Seconds each file, or each case of a divisible file, took in an earlier run. Only the slow ones are listed.
TIMES = Path(__file__).with_name("times.json")
_QUICK = 0.4


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--part", metavar="K/N", help="run only part K of N; the parts together are every test")


def unit(item: pytest.Item) -> str:
    """What stays together: a file, because its tests share prepared data, or one case of a divisible test."""
    name = item.nodeid.split("::")[0].replace("\\", "/")
    return item.nodeid.replace("\\", "/") if item.get_closest_marker("divisible") else name


def divide(units: Iterable[str], parts: int, times: dict[str, float]) -> dict[str, int]:
    """The part of each unit, longest first, each to the part with the least work so far. Always the same answer."""
    work = [0.0] * parts
    out: dict[str, int] = {}
    for name in sorted(set(units), key=lambda u: (-times.get(u, _QUICK), u)):
        least = work.index(min(work))
        out[name] = least
        work[least] += times.get(name, _QUICK)
    return out


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        item.add_marker(level(item.nodeid.split("::")[0]))
    choice = config.getoption("--part")
    if choice is None:
        return
    try:
        number, parts = (int(x) for x in choice.split("/"))
    except ValueError:
        raise pytest.UsageError("--part needs a value such as 1/4") from None
    if not 1 <= number <= parts:
        raise pytest.UsageError(f"--part {choice}: there is no such part")
    times = json.loads(TIMES.read_text(encoding="utf-8")) if TIMES.exists() else {}
    places = divide((unit(i) for i in items), parts, times)
    here = [i for i in items if places[unit(i)] == number - 1]
    elsewhere = [i for i in items if places[unit(i)] != number - 1]
    config.hook.pytest_deselected(items=elsewhere)
    items[:] = here
