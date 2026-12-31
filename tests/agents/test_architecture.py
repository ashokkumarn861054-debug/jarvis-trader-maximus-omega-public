"""The agents are calculations. They must not reach the database, the network, a broker, or order placement."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIVISIONS = sorted((ROOT / "services" / "agents" / "divisions").glob("*.py"))
FORBIDDEN = (
    "adapters", "apps", "httpx", "infrastructure", "requests", "services.accounts", "services.ai_gateway",
    "services.brokers", "services.execution.gateway", "services.execution.paper", "services.jobs",
    "services.market_data",
    "services.monitoring", "socket", "sqlalchemy", "subprocess", "urllib", "websockets", "os", "shutil",
)  # fmt: skip


def imported(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize("path", DIVISIONS, ids=lambda p: p.stem)
def test_division_imports_only_calculations(path: Path) -> None:
    wrong = {n for n in imported(path) for bad in FORBIDDEN if n == bad or n.startswith(bad + ".")}
    assert wrong == set()


@pytest.mark.parametrize("path", DIVISIONS, ids=lambda p: p.stem)
def test_division_never_evaluates_text_as_code_or_opens_files(path: Path) -> None:
    calls = {
        node.func.id
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert calls & {"eval", "exec", "open", "compile", "__import__"} == set()


def test_the_supervisor_and_runner_cannot_place_orders_either() -> None:
    for name in ("supervisor.py", "runner.py", "platform.py"):
        source = (ROOT / "services" / "agents" / name).read_text(encoding="utf-8")
        for call in ("place_order", ".submit(order", ".execute_order", ".close_position", ".cancel_order"):
            assert call not in source, f"{name}: {call}"
