"""Repository secret scan and safety-lock check.

Looks at every tracked file for the key formats of the services this application can use. It is a last net, not a
proof: a password or a token with no recognisable shape passes it.
"""

from __future__ import annotations

import importlib.metadata
import re
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.configuration.settings import Settings  # noqa: E402

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI API key", re.compile(r"sk-(?:proj-[A-Za-z0-9_\-]{20,}|[A-Za-z0-9]{24,})")),
    ("Google API key", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("GitHub token", re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Alpaca key", re.compile(r"\b(?:PK|AK)(?=[A-Z0-9]*[0-9])[A-Z0-9]{18}\b")),
    ("Broker or sign-in token", re.compile(r"eyJ[\w\-]{20,}\.eyJ[\w\-]{20,}\.[\w\-]{20,}")),
    ("Private key", re.compile(r"-----BEGIN (RSA |EC |OPENSSH |ED25519 )?PRIVATE KEY-----")),
)


def scan_repository(root: Path) -> list[str]:
    """``file: matched kind`` for every tracked file that holds something shaped like a key."""
    findings: list[str] = []
    git = shutil.which("git") or "/usr/bin/git"
    # Fixed arguments, no shell.
    tracked = subprocess.run(  # noqa: S603  # nosec B603
        [git, "ls-files", "-z"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    for name in filter(None, tracked):
        path = root / name
        if not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        findings += [f"{name}: matched {label}" for label, pattern in SECRET_PATTERNS if pattern.search(text)]
    return findings


def main() -> int:
    findings = scan_repository(ROOT)
    if findings:
        print("SECURITY_SCAN_FAIL", file=sys.stderr)
        for finding in findings:
            print(f"  {finding}", file=sys.stderr)
        return 1
    if Settings(env="test").live_trading_enabled is not False:
        print("SECURITY_SCAN_FAIL: real-money trading is not locked off", file=sys.stderr)
        return 1
    packages = sum(1 for _ in importlib.metadata.distributions())
    print(f"SECURITY_SCAN_PASS tracked_secrets=0 live_trading_enabled=False installed_packages={packages}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
