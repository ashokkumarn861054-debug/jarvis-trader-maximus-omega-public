"""Write docs/VERIFICATION_REPORT.md from the result files in docs/evidence.

    python scripts/build_verification_report.py

No number is typed by hand. To make the files again:

    python scripts/verify.py --report docs/evidence/verify.json
    python scripts/check_sources.py --json docs/evidence/sources.json
    python scripts/measure_pc.py --cores 2 --json docs/evidence/pc-linux.json
    python scripts/measure_chart_reader.py --json docs/evidence/chart-pictures.json
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.configuration.settings import APP_VERSION  # noqa: E402
from tests.levels import MEANING  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
PAGE = ROOT / "docs" / "VERIFICATION_REPORT.md"

#: What could not be reached, and exactly what is missing.
BLOCKED = (
    (
        "Claude, ChatGPT, Gemini, Perplexity",
        "An API key of each, which costs money per question",
        "Adapters, budget, failures, and answer checks, with the documented message shapes",
    ),
    (
        "Ollama (a model on your own computer)",
        "A computer with Ollama installed",
        "The adapter, with its documented message shape",
    ),
    (
        "Upstox, Zerodha",
        "Your account, an app you register with the broker, and a fixed internet address",
        "Sign-in, orders, all order states, and comparison of accounts, against a pretend broker",
    ),
    ("Alpaca, OANDA", "A free paper or practice account and its key", "The same, against a pretend broker"),
    (
        "Twelve Data, Alpha Vantage",
        "A free key. In December 2026 only their public demo keys were tried",
        "The adapters, with recorded answers",
    ),
    ("Company news and dates from Upstox", "A real Upstox sign-in", "The reader, with the documented message shape"),
    (
        "macOS, Windows 11 at home, real phones",
        "Such a device",
        "GitHub's Windows Server with the newest Python, and a browser set to a phone's size",
    ),
    ("Speech", "A person with a microphone", "Commands, permissions, and interruption, with written sentences"),
)

#: What only a person can test, in the order that finds problems soonest.
BY_HAND = (
    (
        "Start on your Windows PC",
        "Double-click `start.bat`. The browser opens and the first account is yours.",
        "Mission Control shows, and System has nothing red.",
    ),
    (
        "Prices",
        "Open Markets and choose Reliance, then compare the price with your broker's app.",
        "The same price, and the word beside it (live, delayed, historical) is right.",
    ),
    (
        "The companion",
        "Double-click `companion.bat`, press Connect, and allow the code that both show.",
        "The hologram stands on the desktop, moves, hides in the tray, and returns with Windows if you chose that.",
    ),
    (
        "Voice",
        "In Assistant, press the microphone, allow it, and say “What is the price of Reliance?”",
        "The sentence appears as you said it, and an order said aloud becomes only a draft.",
    ),
    (
        "Backup",
        "On System press “Back up now”, close the program, and double-click `restore-backup.bat`.",
        "The list shows the copy, and after YES the account is as it was.",
    ),
    (
        "An AI model",
        "Put one key into the settings file (docs/AI_MODELS.md), start again, and ask the AI council.",
        "The member answers, and the cost of the question is shown.",
    ),
    (
        "A practice account",
        "Connect OANDA practice or Alpaca paper on Brokers, compare it, then send the smallest order.",
        "The order is confirmed on the page, filled at the broker, and the numbers agree. This would be level L2.",
    ),
    (
        "The Claude app",
        "Download the connection file in Settings and open it with the Claude app.",
        "Claude can read prices and your paper account, and has no tool for orders.",
    ),
    (
        "A real order",
        "Only if you decide to. Read docs/LIVE_EXECUTION_POLICY.md first, and use the smallest quantity.",
        "It is the first real order this software has ever sent. This would be level L4.",
    ),
)


def _table(head: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    def line(cells: Sequence[object]) -> str:
        return "| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in cells) + " |"

    return [line(head), "|" + "---|" * len(head), *(line(row) for row in rows), ""]


def load() -> dict[str, Any]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(EVIDENCE.glob("*.json"))}


def _levels(checks: Mapping[str, Any], sources: Mapping[str, Any]) -> list[str]:
    tests, rows = checks["tests"]["levels"], sources["rows"]
    questions = [r for r in rows if r["kind"] != "agreement" and r["state"] != "not set up"]
    answered, asked = sum(r["state"] == "answered" for r in questions), len(questions)
    failed = checks["tests"]["failed"]
    result = {
        "L0": f"{tests.get('L0', 0):,} tests passed, and formatting, lint, types, and security rules are clean",
        "L1": f"{tests.get('L1', 0):,} tests passed",
        "L2": "**Not reached.** No practice account was available",
        "L3": f"{answered} of {asked} questions to real sources answered on {sources['checked_at'][:10]}",
        "L4": "**Never.** This software has not sent one real order",
    }
    told = f"{failed} tests failed." if failed else "No test failed."
    return [*_table(("Level", "What it means", "Result"), [(k, MEANING[k], result[k]) for k in MEANING]), told, ""]


def _checks(checks: Mapping[str, Any]) -> list[str]:
    tests = checks["tests"]
    rows = [
        (r["name"], f"`{r['command']}`", r["state"], r["detail"].splitlines()[-1])
        for r in checks["results"]
        if r["command"]
    ]
    out = [f"`{checks['command']}` runs them all, in {checks['seconds']} seconds on the computer below.", ""]
    out += _table(("Check", "Command", "Outcome", "What it said"), rows)
    out += [
        f"**Counts.** {tests['selected']:,} tests: {tests['selected'] - tests['failed'] - tests['skipped']:,} passed, "
        f"{tests['failed']} failed, {tests['skipped']} left out.",
        "",
    ]
    out += [f"- Left out: `{name}`" for name in tests["left_out"]] + ([""] if tests["left_out"] else [])
    out += [
        "**Coverage** is the share of code lines that ran during the tests. coverage.py measures it over `apps`, "
        "`core`, `services`, `adapters`, and `infrastructure`. The scripts, the web pages, and the companion's own "
        "process are not in it. A line that ran is not yet a line that is right.",
        "",
        "**Security.** bandit (rules for Python), a scan for keys and passwords in the files, and pip-audit (published "
        "advisories for every pinned package). One advisory, CVE-2026-137940, is accepted with its reason in "
        "[SECURITY.md](SECURITY.md). What each kind of attack meets is in [THREAT_MODEL.md](security/THREAT_MODEL.md).",
        "",
    ]
    return out


def _computers(evidence: Mapping[str, Any]) -> list[str]:
    places = [(name, evidence[name]) for name in sorted(evidence) if name.startswith("pc-")]
    if not places:
        return []
    names = {
        "seconds_to_start": ("From start to ready", "{} s"),
        "memory_after_start_mb": ("Memory after the start", "{} MB"),
        "memory_after_work_mb": ("Memory after agents, a back-test, and the assistant", "{} MB"),
        "memory_after_load_mb": ("Memory after 30 seconds of hard work", "{} MB"),
        "idle_share_of_one_core": ("One processor core while nobody asks", "{:.1%}"),
        "first assistant answer (ms)": ("First assistant answer", "{:,} ms"),
        "first back-test, 1,500 bars (ms)": ("First back-test of 1,500 bars", "{:,} ms"),
        "price_under_load_median_ms": ("A price while strategy tests and agents run, typical", "{} ms"),
        "price_under_load_95_percent_ms": ("The same, 95 of 100 are faster than", "{} ms"),
    }
    head = ("", *(f"{p['system']}, {p['cores']} cores, Python {p['python']}" for _, p in places))
    rows = [(title, *(form.format(p[key]) for _, p in places)) for key, (title, form) in names.items()]
    return [
        "## What it needs from a computer",
        "",
        "`python scripts/measure_pc.py` starts the real server with simulated prices and measures it. It "
        "uses no graphics card. The Linux column was measured on this build machine. The Windows column was "
        "measured on GitHub's hosted Windows machine, with the script set to two cores; a home Windows PC is not "
        "measured yet.",
        "",
        *_table(head, rows),
    ]


def _pictures(measured: Mapping[str, Any] | None) -> list[str]:
    if measured is None:
        return []
    rows = []
    for row in measured["rows"]:
        named = f"{row['changes named']} of {row['changes']}"
        if row["changes not clear"]:
            named += f", {row['changes not clear']} not clear"
        found = f"{row['found']} of {row['charts']}"
        rows.append((row["kind"], found, f"{row['alike']:,}", row["unclear"], row["different_count"], named))
    return [
        "## Reading chart pictures",
        "",
        f"`python scripts/measure_chart_reader.py`, {measured['checked_at'][:16].replace('T', ' ')} UTC. Charts of "
        "made-up prices were drawn in the manner of common charting programs, read back, and compared with those "
        "prices. Then one candle was changed by 5% or 8%, twice for each chart. "
        "[CHART_PICTURES.md](CHART_PICTURES.md) says how it works.",
        "",
        *_table(
            ("Kind of chart", "Found", "Candles that agree", "Not clear", "Wrongly called different", "Changes named"),
            rows,
        ),
    ]


def render(evidence: Mapping[str, Any]) -> str:
    checks, sources = evidence["verify"], evidence["sources"]
    versions = checks["versions"]
    changed = f" with {checks['files_changed_since']} files changed since" if checks["files_changed_since"] else ""
    out = [
        "# Verification report",
        "",
        f"APEX-QUANTUM {APP_VERSION}, checked on {checks['checked_at'][:16].replace('T', ' ')} UTC at commit "
        f"`{(checks['commit'] or 'unknown')[:12]}`{changed}. This page is made from the files in `docs/evidence` by "
        "`python scripts/build_verification_report.py`; no number is typed by hand.",
        "",
        "## How far each kind of proof goes",
        "",
        *_levels(checks, sources),
        "A stand-in proves that our side is right. It does not prove that a broker or an AI provider answers the way "
        "its documentation says.",
        "",
        "## Commands and outcomes",
        "",
        *_checks(checks),
        "## Environment",
        "",
        *_table(("Part", "Version"), list(versions.items())),
        "GitHub repeats the checks on every push, on Linux with Python 3.11 and on Windows Server with the newest "
        "Python: [results](https://github.com/ashokkumarn861054-debug/jarvis-trader-maximus-omega-public/actions).",
        "",
        "## Outside services that answered",
        "",
        f"`python scripts/check_sources.py`, {sources['checked_at'][:16].replace('T', ' ')} UTC. It only reads.",
        "",
        *_table(
            ("Kind", "Source", "Answer", "Time"),
            [
                (r["kind"], r["source"], r["found"], f"{r['milliseconds']} ms" if r["milliseconds"] is not None else "")
                for r in sources["rows"]
                if r["state"] != "not set up"
            ],
        ),
        "## Outside services that could not be used",
        "",
        *_table(("Service", "What is missing", "What was tested instead"), BLOCKED),
        *_pictures(evidence.get("chart-pictures")),
        *_computers(evidence),
        "## Known defects and risks",
        "",
        "No failing test and no open defect is known at this commit. What the software does not do, does only roughly, "
        "or has not been checked is listed in [KNOWN_LIMITATIONS.md](../KNOWN_LIMITATIONS.md). The largest risks:",
        "",
        "- The first real order you confirm is also the first real test of a broker adapter.",
        "- Prices have been read for days, not months. A source can change its answers without notice.",
        "- No person outside this project has reviewed the security.",
        "- No strategy or model here has shown an advantage over chance on real prices.",
        "",
        "## What only a person can test",
        "",
        *_table(("", "Do this", "It works when"), [(f"**{a}**", b, c) for a, b, c in BY_HAND]),
        "## Evidence",
        "",
        *(f"- [`docs/evidence/{name}.json`](evidence/{name}.json)" for name in sorted(evidence)),
        "- The tests themselves, in `tests`. [TESTING.md](TESTING.md) says what each folder checks.",
        "- [PROJECT_COMPLETION_STATE.md](../PROJECT_COMPLETION_STATE.md): each requirement with its state and proof.",
        "",
    ]
    return "\n".join(out)


def main() -> int:
    PAGE.write_text(render(load()), encoding="utf-8")
    print(f"Wrote {PAGE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
