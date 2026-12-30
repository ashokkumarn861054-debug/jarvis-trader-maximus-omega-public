"""Write PROJECT_COMPLETION_STATE.md from PROJECT_REQUIREMENTS_LEDGER.json.

The counts in the dashboard are always worked out from the ledger, never typed in. A test checks that the page is
current and that the ledger's evidence exists.

    python scripts/build_completion_state.py
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "PROJECT_REQUIREMENTS_LEDGER.json"
PAGE = ROOT / "PROJECT_COMPLETION_STATE.md"

#: What each state means. No state says more than its evidence.
STATES = {
    "NOT STARTED": "Left out, with the reason",
    "IN PROGRESS": "Being built",
    "IMPLEMENTED": "Built, and it still needs something that is not in the repository, or a person's look",
    "LOCALLY VERIFIED": "Tests with labelled stand-ins pass (levels L0 and L1)",
    "SANDBOX VERIFIED": "It worked with a provider's practice account (L2)",
    "LIVE READ-ONLY VERIFIED": "It worked with the real service, reading only (L3)",
    "LIVE EXECUTION VERIFIED": "A real order went through it (L4)",
}
#: States that need evidence.
PROVEN = tuple(name for name in STATES if name.endswith("VERIFIED"))
FIELDS = (
    "id",
    "area",
    "description",
    "priority",
    "depends_on",
    "implementation",
    "acceptance",
    "evidence",
    "status",
    "remaining",
    "blocker",
)


def _cell(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ")


def render(ledger: dict[str, Any]) -> str:
    rows = ledger["requirements"]
    counts = Counter(row["status"] for row in rows)
    state = ledger["state"]
    lines = [
        "# Project completion state",
        "",
        "Written from [PROJECT_REQUIREMENTS_LEDGER.json](PROJECT_REQUIREMENTS_LEDGER.json) by",
        "`python scripts/build_completion_state.py`. Change the ledger, not this page.",
        "",
        f"**Release classification:** {state['classification']}",
        "",
        "## Dashboard",
        "",
        "| State | What it means | Requirements |",
        "|---|---|---|",
        *(f"| {name} | {meaning} | {counts[name]} |" for name, meaning in STATES.items()),
        f"| **All** | | {len(rows)} |",
        "",
        f"- **Critical unresolved defects:** {state['critical_defects']}",
        f"- **Current priority:** {state['current_priority']}",
        f"- **Last successful verification:** {state['last_verification']}",
        f"- **Next task:** {state['next_task']}",
        "",
        "## Waiting on something outside the repository",
        "",
    ]
    blocked = [row for row in rows if row["blocker"] and row["status"] != "NOT STARTED"]
    lines += [f"- **{row['id']}** {row['description']} Needs: {row['blocker']}" for row in blocked] or ["Nothing."]
    lines += ["", "## Left out for now", ""]
    deferred = [row for row in rows if row["blocker"] and row["status"] == "NOT STARTED"]
    lines += [f"- **{row['id']}** {row['description']} Reason: {row['blocker']}" for row in deferred] or ["Nothing."]
    lines += ["", "## Built, and still needs a person's look", ""]
    unverified = [row for row in rows if not row["blocker"] and row["status"] not in PROVEN]
    lines += [f"- **{row['id']}** {row['description']} Remaining: {row['remaining']}" for row in unverified] or [
        "Nothing."
    ]
    for area in dict.fromkeys(row["area"] for row in rows):
        lines += [
            "",
            f"## {area}",
            "",
            "| ID | Priority | Requirement | State | What is left |",
            "|---|---|---|---|---|",
        ]
        lines += [
            f"| {row['id']} | {row['priority']} | {_cell(row['description'])} | {row['status']} "
            f"| {_cell(row['remaining'])} |"
            for row in rows
            if row["area"] == area
        ]
    lines += ["", "## Picking the work up again", ""]
    lines += [f"- {line}" for line in state["continuity"]]
    lines += ["", "```bash", *state["commands"], "```", ""]
    return "\n".join(lines)


def load() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(LEDGER.read_text(encoding="utf-8"))
    return data


def main() -> int:
    PAGE.write_text(render(load()), encoding="utf-8", newline="\n")
    print(f"wrote {PAGE.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
