"""Sets up JARVIS TRADER on this computer, starts it, and opens it in the browser.

Double-click ``start.bat`` on Windows, or run ``python3 start.py`` on macOS and Linux. The first run installs what the
application needs into a folder of its own; later runs start at once. It uses only Python's standard library, because
it runs before anything is installed.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess  # nosec B404
import sys
import venv
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OLDEST = (3, 11)
UPSTOX = "JARVIS_UPSTOX_PRIVATE_USE_ACK"


def environment_folder(home: Path, *, windows: bool) -> Path:
    """Windows refuses paths over 260 characters, which a long download folder plus an installed package exceeds.

    The folder is not in AppData, because the Python from the Microsoft Store puts what it writes there elsewhere.
    """
    return home / ".jarvis-trader" / "venv" if windows else ROOT / ".venv"


def interpreter(folder: Path, *, windows: bool) -> Path:
    return folder / "Scripts" / "python.exe" if windows else folder / "bin" / "python"


def _run(*command: str) -> int:
    # Fixed arguments, no shell.
    return subprocess.run(command, cwd=ROOT, check=False).returncode  # noqa: S603  # nosec B603


def install(folder: Path, *, windows: bool) -> bool:
    """Install the packages, unless the same list is already installed."""
    python = interpreter(folder, windows=windows)
    packages = ROOT / "requirements.txt"
    wanted = hashlib.sha256(packages.read_bytes() + sys.version.encode()).hexdigest()
    mark = folder / "jarvis-installed.txt"
    if python.is_file() and mark.is_file() and mark.read_text(encoding="utf-8") == wanted:
        return True
    print("Installing JARVIS TRADER. This happens once and needs the internet and a few minutes.", flush=True)
    mark.unlink(missing_ok=True)
    # Built again from nothing, so a half-finished earlier attempt cannot get in the way.
    venv.EnvBuilder(with_pip=True, clear=True, symlinks=not windows).create(folder)
    if _run(str(python), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(packages)) != 0:
        print("\nThe installation failed. The reason is in the lines above. Check the internet, then start again.")
        return False
    mark.write_text(wanted, encoding="utf-8")
    return True


def first_settings(target: Path, ask: Callable[[str], str] | None) -> None:
    """Make ``.env`` on the first run. An existing one is never changed."""
    if target.exists():
        return
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    if ask is not None:
        print(
            "\nPrices of Indian shares come from Upstox. Upstox allows this only for your own private use,\n"
            "and asks that you have an Upstox account. Crypto and currency prices need nothing."
        )
        try:
            reply = ask("Do you have an Upstox account, and will you use the prices only for yourself? (y/n) ")
        except EOFError:
            # Nobody is there. Windows says otherwise when the input is its empty device.
            reply = ""
        if reply.strip().lower() in ("y", "yes"):
            text = text.replace(f"{UPSTOX}=false", f"{UPSTOX}=true")
        print(f"You can change this later in {target}\n", flush=True)
    target.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set up and start JARVIS TRADER.")
    parser.add_argument("--install-only", action="store_true", help="install, but do not start")
    args = parser.parse_args(argv)
    if sys.version_info < OLDEST:
        print("JARVIS TRADER needs Python 3.11 or newer. Get it from https://www.python.org/downloads/")
        return 2
    windows = os.name == "nt"
    folder = environment_folder(Path.home(), windows=windows)
    try:
        if not install(folder, windows=windows):
            return 1
        if args.install_only:
            print(f"Installed in {folder}")
            return 0
        first_settings(ROOT / ".env", input if sys.stdin.isatty() else None)
        return _run(str(interpreter(folder, windows=windows)), "-m", "apps.api", "--open")
    except KeyboardInterrupt:
        # Ctrl+C is how a person stops it.
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
