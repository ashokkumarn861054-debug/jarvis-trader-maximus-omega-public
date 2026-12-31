"""Check everything with one command: ``python scripts/verify.py``.

It runs what the continuous integration runs, with independent parts at the same time, and prints one line for each.
A check that cannot run here, such as one that needs Node.js or a network, is reported as not run and never as passed.
Nothing here needs a key or an account, and nothing touches your data: every part uses its own temporary folder.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
import xml.etree.ElementTree as ET  # nosec B405
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.levels import level  # noqa: E402

CODE = ("core", "services", "adapters", "infrastructure", "apps", "scripts")
#: Has no fixed release yet, and this application never calls the affected function. A test guards that.
_ACCEPTED_ADVISORIES = ("CVE-2026-137940",)
PASSED, FAILED, NOT_RUN = "passed", "FAILED", "not run"
#: What each check runs, for the report.
COMMANDS = {
    "format": "ruff format --check .",
    "lint": "ruff check .",
    "types": f"mypy {' '.join(CODE)} start.py",
    "secrets in the files": "python -m scripts.security_scan",
    "security rules": f"bandit -q -r {' '.join(CODE)}",
    "known vulnerabilities": "pip-audit -r requirements.txt --no-deps --disable-pip --ignore-vuln CVE-2026-137940",
    "web scripts": "node --check on every file of apps/web",
    "migrations": "python -m scripts.migrate; alembic downgrade base; alembic upgrade head",
    "all tests together": "pytest",
    "coverage": "coverage report",
    "the running server": "python -m scripts.live_smoke_test",
}
#: Packages that decide the results.
PACKAGES = ("fastapi", "pydantic", "sqlalchemy", "numpy", "scipy", "scikit-learn", "xgboost-cpu", "httpx", "pytest")


@dataclass(frozen=True)
class Result:
    name: str
    state: str
    detail: str
    seconds: float


def _run(command: list[str], **changes: str) -> tuple[int, str]:
    environment = {**os.environ, "PYTHONUTF8": "1", "OMP_NUM_THREADS": "1", **changes}
    done = subprocess.run(  # noqa: S603  # nosec B603
        command, cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8", check=False
    )
    return done.returncode, (done.stdout + done.stderr).strip()


def _tool(name: str, *arguments: str) -> Callable[[], tuple[str, str]]:
    def check() -> tuple[str, str]:
        code, text = _run([sys.executable, "-m", name, *arguments])
        if code and f"No module named {name}" in text:
            return NOT_RUN, f"{name} is not installed: pip install -r requirements-dev.txt"
        clean = "nothing found" if name == "bandit" else (text.splitlines() or ["clean"])[-1]
        return (PASSED, clean) if code == 0 else (FAILED, text)

    return check


def _secrets() -> tuple[str, str]:
    code, text = _run([sys.executable, "-m", "scripts.security_scan"])
    return (PASSED if code == 0 else FAILED), text


def _advisories() -> tuple[str, str]:
    accepted = [part for name in _ACCEPTED_ADVISORIES for part in ("--ignore-vuln", name)]
    code, text = _run(
        [sys.executable, "-m", "pip_audit", "-r", "requirements.txt", "--no-deps", "--disable-pip", *accepted]
    )
    if code == 0:
        return PASSED, text.splitlines()[-1] if text else "no known vulnerability"
    if "No module named" in text or "ConnectionError" in text or "Max retries" in text:
        return NOT_RUN, "it needs pip-audit and a network"
    return FAILED, text


def _web() -> tuple[str, str]:
    node = shutil.which("node")
    if node is None:
        return NOT_RUN, "it needs Node.js"
    files = sorted((ROOT / "apps" / "web").rglob("*.js"))
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda f: _run([node, "--check", str(f)]), files))
    wrong = [text for code, text in answers if code]
    return (FAILED, "\n".join(wrong)) if wrong else (PASSED, f"{len(files)} files")


def _migrations() -> tuple[str, str]:
    with tempfile.TemporaryDirectory() as folder:
        url = f"sqlite:///{Path(folder).as_posix()}/check.db"
        for arguments in (("scripts.migrate",), ("alembic", "downgrade", "base"), ("alembic", "upgrade", "head")):
            code, text = _run([sys.executable, "-m", *arguments], APEX_DATABASE_URL=url, APEX_DATA_DIR=folder)
            if code:
                return FAILED, text
    return PASSED, "up, down, and up again"


def _smoke() -> tuple[str, str]:
    code, text = _run([sys.executable, "-m", "scripts.live_smoke_test"])
    said = next((line for line in text.splitlines() if "SMOKE" in line.upper()), "it started, answered, and stopped")
    return (PASSED, said) if code == 0 else (FAILED, text)


@dataclass
class Counts:
    selected: int = 0
    failed: int = 0
    skipped: int = 0
    #: Tests that passed, by level, and the names of those that were left out with the reason.
    levels: Counter[str] = field(default_factory=Counter)
    left_out: list[str] = field(default_factory=list)

    def add(self, report: Path) -> None:
        # Written by the test runner a moment ago.
        root = ET.parse(report).getroot()  # noqa: S314  # nosec B314
        for suite in root.iter("testsuite"):
            self.selected += int(suite.get("tests", 0))
            self.failed += int(suite.get("failures", 0)) + int(suite.get("errors", 0))
            self.skipped += int(suite.get("skipped", 0))
        for case in root.iter("testcase"):
            skipped = case.find("skipped")
            if skipped is not None:
                self.left_out.append(f"{case.get('classname')}::{case.get('name')}: {skipped.get('message')}")
            elif case.find("failure") is None and case.find("error") is None:
                self.levels[level(str(case.get("classname")))] += 1


def _tests(part: int, parts: int, folder: Path, coverage: bool) -> Callable[[], tuple[str, str]]:
    def check() -> tuple[str, str]:
        report = folder / f"part{part}.xml"
        measured = [f"--cov={name}" for name in CODE if name != "scripts"] + ["--cov-report="] if coverage else []
        code, text = _run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--part", f"{part}/{parts}",
             f"--junitxml={report}", *measured],
            COVERAGE_FILE=str(folder / f".coverage.{part}"),
        )  # fmt: skip
        last = (text.splitlines() or ["no output"])[-1]
        return (PASSED, last) if code == 0 else (FAILED, text)

    return check


def _sum(total: Counts) -> tuple[str, str]:
    """The parts must add up to every test there is, or something was left out without anybody noticing."""
    _, text = _run([sys.executable, "-m", "pytest", "--collect-only", "-p", "no:cacheprovider"])
    known = sum(1 for line in text.splitlines() if "::" in line)
    detail = f"{total.selected} of {known} tests ran, {total.failed} failed, {total.skipped} skipped"
    return (PASSED if known == total.selected and not total.failed else FAILED), detail


def _coverage(folder: Path) -> tuple[str, str]:
    kept = str(folder / ".coverage")
    _run([sys.executable, "-m", "coverage", "combine", str(folder)], COVERAGE_FILE=kept)
    code, text = _run([sys.executable, "-m", "coverage", "report"], COVERAGE_FILE=kept)
    return (PASSED if code == 0 else FAILED), " ".join((text.splitlines() or ["none"])[-1].split())


def _versions() -> dict[str, str]:
    """What the results were made with."""
    out = {"Python": platform.python_version(), "system": platform.platform(), "processors": str(os.cpu_count())}
    node = shutil.which("node")
    if node is not None:
        out["Node.js"] = _run([node, "--version"])[1]
    out["PostgreSQL"] = "used" if os.environ.get("APEX_TEST_POSTGRES_URL") else "not used"
    for name in PACKAGES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = "not installed"
    return out


def _commit() -> tuple[str | None, int]:
    """The commit that is checked, and how many files differ from it."""
    git = shutil.which("git")
    code, text = _run([git, "rev-parse", "HEAD"]) if git else (1, "")
    if git is None or code:
        return None, 0
    return text, len(_run([git, "status", "--porcelain"])[1].splitlines())


def _save_times(folder: Path) -> None:
    """Remember what was slow, so that the next run divides the work evenly."""
    spent: dict[str, float] = {}
    for report in folder.glob("part*.xml"):
        for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314  # nosec B314
            parts = str(case.get("classname", "")).split(".")
            while len(parts) > 1 and not parts[-1].startswith("test_"):
                parts.pop()  # the name of a class
            module = "/".join(parts) + ".py"
            name = module if "hostile_input" not in module else f"{module}::{case.get('name')}"
            spent[name] = spent.get(name, 0.0) + float(case.get("time", 0))
    slow = {k: round(v, 1) for k, v in sorted(spent.items()) if v >= 1.0}
    (ROOT / "tests" / "times.json").write_text(json.dumps(slow, indent=1) + "\n", encoding="utf-8")


def _without_report(given: Sequence[str]) -> list[str]:
    """What was asked for, without the file that the result goes to. That one differs from run to run."""
    out: list[str] = []
    for i, word in enumerate(given):
        if word.split("=")[0] != "--report" and (i == 0 or given[i - 1] != "--report"):
            out.append(word)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--parts", type=int, default=min(8, os.cpu_count() or 2), help="processes for the tests")
    parser.add_argument("--no-coverage", action="store_true", help="a little faster")
    parser.add_argument("--static", action="store_true", help="everything except the tests and the running server")
    parser.add_argument("--save-times", action="store_true", help="update tests/times.json")
    parser.add_argument("--report", type=Path, help="write the results to this file as JSON")
    options = parser.parse_args()

    started = time.monotonic()
    commit, changed = _commit()
    static: list[tuple[str, Callable[[], tuple[str, str]]]] = [
        ("format", _tool("ruff", "format", "--check", ".")),
        ("lint", _tool("ruff", "check", ".")),
        ("types", _tool("mypy", *CODE, "start.py")),
        ("secrets in the files", _secrets),
        ("security rules", _tool("bandit", "-q", "-r", *CODE)),
        ("known vulnerabilities", _advisories),
        ("web scripts", _web),
        ("migrations", _migrations),
    ]
    results: list[Result] = []

    def carry_out(steps: list[tuple[str, Callable[[], tuple[str, str]]]]) -> None:
        for name, check in steps:
            begun = time.monotonic()
            state, detail = check()
            result = Result(name, state, detail, round(time.monotonic() - begun, 1))
            results.append(result)
            short = detail if state == FAILED else (detail.splitlines() or [""])[-1][:110]
            print(f"{state:8} {name} ({result.seconds:.0f}s): {short}", flush=True)

    with tempfile.TemporaryDirectory() as place:
        folder = Path(place)
        # The short checks share one lane, so that they do not slow the tests down much.
        lanes = [static]
        if not options.static:
            lanes += [
                [(f"tests {n}/{options.parts}", _tests(n, options.parts, folder, not options.no_coverage))]
                for n in range(1, options.parts + 1)
            ]
        with ThreadPoolExecutor(len(lanes)) as pool:
            for job in [pool.submit(carry_out, lane) for lane in lanes]:
                job.result()
        total = Counts()
        if not options.static:
            for report in folder.glob("part*.xml"):
                total.add(report)
            carry_out([("all tests together", lambda: _sum(total))])
            if not options.no_coverage:
                carry_out([("coverage", lambda: _coverage(folder))])
            if options.save_times and not total.failed:
                _save_times(folder)
            carry_out([("the running server", _smoke)])

    wrong = [r for r in results if r.state == FAILED]
    missing = [r for r in results if r.state == NOT_RUN]
    print(f"\n{len(results)} checks in {time.monotonic() - started:.0f}s: {len(wrong)} failed, {len(missing)} not run.")
    if options.report:
        content: dict[str, Any] = {
            "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "commit": commit,
            "files_changed_since": changed,
            "command": " ".join(["python", "scripts/verify.py", *_without_report(sys.argv[1:])]),
            "seconds": round(time.monotonic() - started),
            "versions": _versions(),
            "tests": {**asdict(total), "levels": dict(sorted(total.levels.items()))},
            "results": [{**asdict(r), "command": COMMANDS.get(r.name)} for r in results],
        }
        options.report.write_text(json.dumps(content, indent=1) + "\n", encoding="utf-8")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
