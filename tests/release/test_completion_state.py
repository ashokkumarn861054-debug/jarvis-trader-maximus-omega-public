"""The requirements ledger must be complete, its evidence must exist, and the dashboard must match it."""

from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path

from scripts.build_completion_state import FIELDS, PAGE, PROVEN, ROOT, STATES, load, render


@cache
def _functions(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return frozenset(node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))


def test_ledger_entries_are_complete_and_honest() -> None:
    rows = load()["requirements"]
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids)), "requirement numbers are not unique"
    for row in rows:
        assert set(row) == set(FIELDS), row["id"]
        assert row["status"] in STATES, row["id"]
        assert row["priority"] in ("P0", "P1", "P2", "P3"), row["id"]
        assert set(row["depends_on"]) <= set(ids), f"{row['id']} depends on a requirement that does not exist"
        assert row["description"] and row["acceptance"], row["id"]
        if row["status"] in PROVEN:
            assert row["evidence"], f"{row['id']} is marked verified without evidence"
        else:
            assert row["blocker"] or row["remaining"], f"{row['id']} does not say what it is waiting for or why"
        # Nothing was ever tried with a practice account or real money. Changing this line needs such a proof.
        assert row["status"] not in ("SANDBOX VERIFIED", "LIVE EXECUTION VERIFIED"), row["id"]
        if row["status"] == "LIVE READ-ONLY VERIFIED":
            assert any(e.startswith("run:") or "evidence/" in e for e in row["evidence"]), row["id"]


def test_the_evidence_named_in_the_ledger_exists() -> None:
    for row in load()["requirements"]:
        for item in row["evidence"]:
            if item.startswith("run:"):
                continue
            name, _, function = item.removeprefix("file:").partition("::")
            path = ROOT / name
            assert path.exists(), f"{row['id']}: {name} does not exist"
            if function:
                assert function in _functions(path), f"{row['id']}: {name} has no {function}"
        for name in row["implementation"]:
            assert (ROOT / name).exists(), f"{row['id']}: {name} does not exist"


def test_the_dashboard_matches_the_ledger() -> None:
    assert PAGE.read_text(encoding="utf-8") == render(load()), "run: python scripts/build_completion_state.py"


def test_the_final_report_has_every_section_the_brief_asks_for() -> None:
    report = (ROOT / "FINAL_PROJECT_COMPLETION_REPORT.md").read_text(encoding="utf-8")
    assert re.findall(r"^## (\d\. .+)$", report, flags=re.MULTILINE) == [
        "1. Completed", "2. Evidence", "3. Not completed", "4. Blockers", "5. Risk", "6. Next action",
    ]  # fmt: skip
