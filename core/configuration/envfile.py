"""Reads a ``.env`` file, so that settings survive a restart without changing the computer's own variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from core.exceptions import ConfigurationError


def read_env_file(path: Path) -> dict[str, str]:
    """``NAME=value`` lines. Quotes around a value are removed, and nothing in it is expanded or run."""
    values: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        line = raw.strip().removeprefix("export ").strip()
        if not line or line.startswith("#"):
            continue
        name, mark, value = line.partition("=")
        name = name.strip()
        if not mark or not name.isidentifier():
            raise ConfigurationError(f"Line {number} of {path.name} is not NAME=value.")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[name] = value
    return values


#: The only setting whose old name is not carried over.
_LIVE = "LIVE_TRADING_ENABLED"


def current_names(values: Mapping[str, str]) -> dict[str, str]:
    """Settings under their present names. Before version 5 they began with ``JARVIS_``, and those still work.

    Where a setting has both names, the present one counts, unless it is empty.
    """
    old, new = "JARVIS_", "APEX_"
    if values.get(f"{old}{_LIVE}", "").strip().lower() in ("1", "true", "yes", "on") and f"{new}{_LIVE}" not in values:
        # In earlier versions this name stopped the start. An upgrade must never turn it into a permission.
        raise ConfigurationError(
            f"{old}{_LIVE} is not used any more. Remove it. To allow real-money trading, read "
            f"docs/LIVE_EXECUTION_POLICY.md and set {new}{_LIVE} yourself."
        )
    known = {new + name[len(old) :]: value for name, value in values.items() if name.startswith(old)}
    for name, value in values.items():
        if not name.startswith(old) and (value or name not in known):
            known[name] = value
    return known


def user_folder(home: Path) -> Path:
    """Where the start file keeps settings and data. A folder from before version 5 is used further as it is."""
    present, earlier = home / ".apex-quantum", home / ".jarvis-trader"
    return earlier if earlier.is_dir() and not present.is_dir() else present


def settings_file(environ: Mapping[str, str] | None = None) -> Path | None:
    """The file named by ``APEX_ENV_FILE``, else ``.env`` in this folder, else ``.env`` in the user's own folder.
    The start file makes the last one, so that a newer download finds the same settings and data."""
    named = current_names(os.environ if environ is None else environ).get("APEX_ENV_FILE", "").strip()
    if named:
        if not Path(named).is_file():
            raise ConfigurationError(f"APEX_ENV_FILE names {named}, which does not exist.")
        return Path(named)
    places = [Path(".env")]
    try:
        places.append(user_folder(Path.home()) / ".env")
    except RuntimeError:  # A service without a user folder.
        pass
    return next((path for path in places if path.is_file()), None)


def environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The process's variables, with the settings file filling in what they leave out."""
    source = current_names(os.environ if environ is None else environ)
    path = settings_file(source)
    return {**current_names(read_env_file(path)), **source} if path else source
