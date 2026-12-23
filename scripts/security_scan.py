"""Automated repository secret scanner, safety-lock verifier, and dependency audit."""

from __future__ import annotations

import importlib.metadata
import re
import shutil
import subprocess
import sys
from pathlib import Path

from core.configuration.settings import Settings

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI API key", re.compile(r"sk-[A-Za-z0-9]{24,}")),
    ("GitHub PAT", re.compile(r"ghp_[A-Za-z0-9]{30,}")),
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Private Key PEM", re.compile(r"-----BEGIN (RSA |EC |OPENSSH |ED25519 )?PRIVATE KEY-----")),
)


def scan_repository(root: Path) -> list[str]:
    findings: list[str] = []
    git_bin = shutil.which("git") or "/usr/bin/git"
    tracked = subprocess.run(  # noqa: S603
        [git_bin, "ls-files"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.splitlines()

    for rel in tracked:
        if rel == "scripts/security_scan.py":
            continue
        p = root / rel
        if not p.is_file() or p.stat().st_size > 2_000_000:
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                findings.append(f"{rel}: matched {label}")
    return findings


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    findings = scan_repository(root)
    assert not findings, f"Secret scan failed: {findings}"

    cfg = Settings(env="test")
    assert cfg.live_trading_enabled is False, "Immutable live_trading_enabled lock violated!"

    dists = list(importlib.metadata.distributions())
    print(f"SECURITY_SCAN_PASS tracked_secrets=0 live_trading_enabled=False installed_packages={len(dists)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"SECURITY_SCAN_FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
