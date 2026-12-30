"""Sets up APEX-QUANTUM on this computer, starts it, and opens it in the browser.

Double-click ``start.bat`` on Windows, or run ``python3 start.py`` on macOS and Linux. ``companion.bat``, or
``python3 start.py --companion``, shows the hologram on the desktop. The first run installs what the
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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OLDEST = (3, 11)
UPSTOX = "APEX_UPSTOX_PRIVATE_USE_ACK"


def own_folder(home: Path) -> Path:
    """Settings and data live here and not in the downloaded folder, so that a newer download finds them.

    The folder is not in AppData, because the Python from the Microsoft Store puts what it writes there elsewhere.
    A folder from before version 5, when the application had another name, is used further as it is.
    """
    present, earlier = home / ".apex-quantum", home / ".jarvis-trader"
    return earlier if earlier.is_dir() and not present.is_dir() else present


def environment_folder(home: Path, *, windows: bool, companion: bool = False) -> Path:
    """Windows refuses paths over 260 characters, which a long download folder plus an installed package exceeds.

    The companion has a small folder of its own: an update of the application then never meets files it has open.
    """
    name = "venv-companion" if companion else "venv"
    return own_folder(home) / name if windows else ROOT / f".{name}"


def interpreter(folder: Path, *, windows: bool) -> Path:
    return folder / "Scripts" / "python.exe" if windows else folder / "bin" / "python"


def _run(*command: str) -> int:
    # Fixed arguments, no shell.
    return subprocess.run(command, cwd=ROOT, check=False).returncode  # noqa: S603  # nosec B603


def install(folder: Path, *, windows: bool, companion: bool = False) -> bool:
    """Install the packages, unless the same list is already installed."""
    python = interpreter(folder, windows=windows)
    packages = ROOT / ("requirements-companion.txt" if companion else "requirements.txt")
    wanted = hashlib.sha256(packages.read_bytes() + sys.version.encode()).hexdigest()
    mark = folder / "apex-installed.txt"
    if python.is_file() and mark.is_file() and mark.read_text(encoding="utf-8") == wanted:
        return True
    what = "the desktop companion" if companion else "APEX-QUANTUM"
    print(f"Installing {what}. This happens once and needs the internet and a few minutes.", flush=True)
    try:
        mark.unlink(missing_ok=True)
        # Built again from nothing, so a half-finished earlier attempt cannot get in the way.
        venv.EnvBuilder(with_pip=True, clear=True, symlinks=not windows).create(folder)
    except PermissionError:
        print(f"\nAn older version is still running and holds its files. Close {what} first, then start this again.")
        return False
    if _run(str(python), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(packages)) != 0:
        print("\nThe installation failed. The reason is in the lines above. Check the internet, then start again.")
        return False
    mark.write_text(wanted, encoding="utf-8")
    return True


def first_settings(target: Path, ask: Callable[[str], str] | None) -> None:
    """Make the settings file on the first run, with the data next to it. An existing one is never changed."""
    if target.exists():
        return
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    text = text.replace("APEX_DATA_DIR=./data", f'APEX_DATA_DIR="{(target.parent / "data").as_posix()}"')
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
    target.parent.mkdir(mode=0o700, exist_ok=True)
    # It may hold keys later, so only the person may read it.
    target.touch(mode=0o600)
    target.write_text(text, encoding="utf-8")


@contextmanager
def clicks_ignored() -> Iterator[None]:
    """A click into the window of Windows 10 selects text, and the program then waits until a key is pressed.

    The application writes a line for every request, so its pages would stop answering after a click.
    """
    if sys.platform != "win32":
        yield
        return
    import ctypes

    quick_edit, extended, standard_input = 0x40, 0x80, -10
    system = ctypes.WinDLL("kernel32")
    system.GetStdHandle.restype = ctypes.c_void_p
    window, before = ctypes.c_void_p(system.GetStdHandle(standard_input)), ctypes.c_uint32()
    known = bool(system.GetConsoleMode(window, ctypes.byref(before)))  # Not when the input is a file.
    if known:
        system.SetConsoleMode(window, (before.value | extended) & ~quick_edit)
    try:
        yield
    finally:
        if known:
            system.SetConsoleMode(window, before.value | extended)


def refusal(python: Path, part: str = "apps.api.main") -> str:
    """What to tell the person when the application stopped because Windows does not load a part of the packages."""
    # Fixed arguments, no shell.
    tried = subprocess.run(  # noqa: S603  # nosec B603
        (str(python), "-c", f"import {part}"),
        cwd=ROOT,
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    refused = [line.strip() for line in tried.stderr.splitlines() if "DLL load failed" in line]
    if not refused:
        return ""
    return (
        f"\nWindows did not load a part of the installed packages:\n  {refused[-1]}\n"
        'If this speaks of a "control policy", it is Smart App Control, a protection of Windows 11.\n'
        'docs\\INSTALLATION.md says what you can do, under "If Windows blocks it".'
    )


def show_companion(python: Path, home: Path, *, windows: bool, patience: float = 4.0) -> int:
    """Start the companion as a program of its own, which stays when this window closes. Its reports go to a file."""
    silent = python.with_name("pythonw.exe")
    command = (str(silent if silent.is_file() else python), "-m", "apps.companion")
    report = own_folder(home) / "companion.log"
    report.parent.mkdir(mode=0o700, exist_ok=True)
    detached = {"creationflags": 0x00000008 | 0x00000200} if windows else {"start_new_session": True}
    with report.open("w", encoding="utf-8") as out:
        # Fixed arguments, no shell.
        started = subprocess.Popen(  # noqa: S603  # nosec B603
            command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=out, **detached
        )
    try:
        result = started.wait(patience)
    except subprocess.TimeoutExpired:
        print("The companion is on your desktop. Right-click it for its menu. You can close this window.")
        return 0
    said = report.read_text(encoding="utf-8", errors="replace").strip()
    print(said or "The companion ended at once, without saying why.")
    if windows and result and (reason := refusal(python, "PySide6.QtWidgets")):
        print(reason)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set up and start APEX-QUANTUM.")
    parser.add_argument("--install-only", action="store_true", help="install, but do not start")
    parser.add_argument("--companion", action="store_true", help="set up and show the desktop companion instead")
    parser.add_argument("--restore", action="store_true", help="go back to one of the backups instead of starting")
    args = parser.parse_args(argv)
    if sys.version_info < OLDEST:
        print("APEX-QUANTUM needs Python 3.11 or newer. Get it from https://www.python.org/downloads/")
        return 2
    windows = os.name == "nt"
    folder = environment_folder(Path.home(), windows=windows, companion=args.companion)
    try:
        if not install(folder, windows=windows, companion=args.companion):
            return 1
        if args.install_only:
            print(f"Installed in {folder}")
            return 0
        if args.companion:
            return show_companion(interpreter(folder, windows=windows), Path.home(), windows=windows)
        if args.restore:
            return _run(str(interpreter(folder, windows=windows)), "-m", "scripts.backup", "choose")
        if not (ROOT / ".env").is_file():  # Somebody who made that file decides where things are.
            first_settings(own_folder(Path.home()) / ".env", input if sys.stdin.isatty() else None)
        print("Starting. The browser opens by itself. The first time, this can take a minute.", flush=True)
        python = interpreter(folder, windows=windows)
        with clicks_ignored():
            result = _run(str(python), "-m", "apps.api", "--open")
        if windows and result == 1 and (reason := refusal(python)):
            print(reason)
        return result
    except KeyboardInterrupt:
        # Ctrl+C is how a person stops it.
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
