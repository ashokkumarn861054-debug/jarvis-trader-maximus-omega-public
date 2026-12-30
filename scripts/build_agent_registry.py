"""Write the machine-readable agent registry and the agent guide from the code and a test run.

    pytest tests/agents --junitxml=agents.xml
    python scripts/build_agent_registry.py agents.xml [--same-results]

When the code of an agent changed, its version in ``services/agents/manifest.py`` has to go up, because stored results
name the version that calculated them. ``--same-results`` says that a change cannot alter any result.

An agent is ``verified`` only when its own behaviour test, its contract test, and its no-data test all passed in
that run. Anything else is ``implemented_unverified``. Outputs: ``agents_registry.json`` and ``docs/AGENTS.md``.
"""

from __future__ import annotations

import ast
import json
import sys
import xml.etree.ElementTree as ET  # nosec B405
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.agents.framework import DIVISIONS, AgentSpec  # noqa: E402
from services.agents.manifest import FIRST_VERSION, PAUSE_AFTER, PAUSE_SECONDS  # noqa: E402
from services.agents.registry import by_division  # noqa: E402


def results(junit: Path) -> dict[str, str]:
    """``module::test[parameter]`` to ``passed``, ``failed``, or ``skipped``."""
    outcome: dict[str, str] = {}
    # The file is written by our own test run.
    for case in ET.parse(junit).getroot().iter("testcase"):  # noqa: S314  # nosec B314
        state = "passed"
        if case.find("failure") is not None or case.find("error") is not None:
            state = "failed"
        elif case.find("skipped") is not None:
            state = "skipped"
        outcome[f"{case.get('classname')}::{case.get('name')}"] = state
    return outcome


def behaviour_tests() -> dict[str, list[str]]:
    """Which tests call ``run("agent_id", ...)``, read from the test sources."""
    found: dict[str, list[str]] = defaultdict(list)
    for path in sorted((ROOT / "tests" / "agents").glob("test_division_*.py")):
        module = f"tests.agents.{path.stem}"
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
                continue
            for call in ast.walk(node):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Name)
                    and call.func.id == "run"
                    and call.args
                    and isinstance(call.args[0], ast.Constant)
                    and isinstance(call.args[0].value, str)
                ):
                    test = f"{module}::{node.name}"
                    if test not in found[call.args[0].value]:
                        found[call.args[0].value].append(test)
    return found


def evidence_for(spec: AgentSpec, own: list[str], outcome: dict[str, str]) -> tuple[str, list[dict[str, str]]]:
    shared = [
        f"tests.agents.test_contracts::test_contract[{spec.id}]",
        f"tests.agents.test_contracts::test_without_any_prices_an_agent_says_why_instead_of_crashing[{spec.id}]",
    ]
    rows = []
    for test in [*own, *shared]:
        # A parametrised behaviour test appears once per case.
        cases = [state for name, state in outcome.items() if name == test or name.startswith(f"{test}[")]
        state = "not_run" if not cases else "passed" if all(c == "passed" for c in cases) else "failed"
        rows.append({"test": test, "result": state})
    verified = bool(own) and all(row["result"] == "passed" for row in rows)
    return ("verified" if verified else "implemented_unverified"), rows


def build(junit: Path) -> dict[str, Any]:
    outcome, own = results(junit), behaviour_tests()
    agents = []
    for specs in by_division().values():
        for spec in specs:
            status, tests = evidence_for(spec, own.get(spec.id, []), outcome)
            agents.append({**spec.as_dict(), "status": status, "test_evidence": tests})
    agents.sort(key=lambda a: a["number"])
    return {
        "total": len(agents),
        "verified": sum(1 for a in agents if a["status"] == "verified"),
        "divisions": dict(DIVISIONS),
        "note": "verified means the agent's own tests passed on scripted data. It does not mean its view of a market "
        "is right, and no agent can place an order.",
        "agents": agents,
    }


def unversioned_changes(before: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """Agents whose code differs from the last registry although their version is the same."""
    known = {a["id"]: a for a in before.get("agents", []) if "code" in a}
    return [
        a["id"] for a in now["agents"]
        if a["id"] in known and a["code"] != known[a["id"]]["code"] and a["version"] == known[a["id"]]["version"]
    ]  # fmt: skip


_KINDS = {"deterministic": "fixed rules", "statistical": "statistics", "machine_learning": "machine learning"}

#: The guide says what an agent reads in words a person would use.
_NEEDS = {
    "bars": "price history",
    "group": "history of several instruments",
    "quote": "a current price",
    "order_book": "an order book",
    "trades": "trade prints",
    "account": "your paper account",
    "order_preview": "a previewed order",
    "experiments": "saved back-tests",
    "forecasts": "earlier forecasts",
    "system": "the application's own state",
    "news": "news you added",
}


def guide(registry: dict[str, Any]) -> str:
    lines = [
        "# Agent guide",
        "",
        "Generated by `scripts/build_agent_registry.py` from the code and a test run. Do not edit by hand.",
        "",
        f"{registry['total']} agents are registered; {registry['verified']} have passing behaviour, contract, and "
        "no-data tests. " + registry["note"],
        "",
        "The full record of each agent, with inputs, outputs, limits, and test names, is in "
        '[`agents_registry.json`](../agents_registry.json). The page "Agents" shows the same and runs them.',
        "",
        "## Rules for all of them",
        "",
        "- An agent reads only the kinds of data it declared. Asking for anything else ends the run as denied.",
        "- None has a way to an order, a limit, a permission, or a secret, and none asks a language model.",
        "- One that lacks data says what is missing. Nothing is put in its place.",
        "- Quick and heavy agents wait in separate queues, and a person's direct request goes before background work.",
        "- Each has a time limit. A run can be stopped, and what was stopped is reported as stopped.",
        f"- After {PAUSE_AFTER} crashes or timeouts in a row an agent rests for {PAUSE_SECONDS / 60:.0f} minutes for "
        "that person. The others go on.",
        "- It is not repeated after a failure, because the same input gives the same result.",
        "- Every run is stored with who asked, the instrument, the result, the prices used, the duration, and the "
        "version and code that calculated it.",
        "- The kind says how it works: fixed rules, statistics (its result has an uncertainty), or machine learning "
        "(judged on bars it did not see).",
    ]
    for letter, title in registry["divisions"].items():
        members = [a for a in registry["agents"] if a["division"] == letter]
        lines += ["", f"## {letter}. {title}", ""]
        lines += ["| # | Agent | Kind | What it does | Needs | Limits |", "|---|---|---|---|---|---|"]
        for agent in members:
            needs = ", ".join(_NEEDS[n] for n in agent["data_needed"]) or "only your input"
            limits = " ".join(agent["limitations"])
            name = f"`{agent['id']}`" + (f" {agent['version']}" if agent["version"] != FIRST_VERSION else "")
            row = (agent["number"], name, _KINDS[agent["kind"]], agent["purpose"], needs, limits)
            lines.append("| " + " | ".join(str(v).replace("|", "\\|") for v in row) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    same, argv = "--same-results" in argv, [a for a in argv if a != "--same-results"]
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    registry, target = build(Path(argv[0])), ROOT / "agents_registry.json"
    if not same and target.is_file():
        changed = unversioned_changes(json.loads(target.read_text(encoding="utf-8")), registry)
        if changed:
            print(f"The code of {', '.join(changed)} changed. Give each a higher version in "
                  "services/agents/manifest.py, or pass --same-results.", file=sys.stderr)  # fmt: skip
            return 1
    target.write_text(json.dumps(registry, indent=1) + "\n", encoding="utf-8", newline="\n")
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "AGENTS.md").write_text(guide(registry), encoding="utf-8", newline="\n")
    print(f"{registry['verified']} of {registry['total']} agents verified")
    return 0 if registry["verified"] == registry["total"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
