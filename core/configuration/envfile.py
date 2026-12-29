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


def settings_file(environ: Mapping[str, str] | None = None) -> Path | None:
    """The file named by ``JARVIS_ENV_FILE``, else ``.env`` in this folder, else ``.jarvis-trader/.env`` in the user's
    own folder. The start file makes the last one, so that a newer download finds the same settings and data."""
    named = (os.environ if environ is None else environ).get("JARVIS_ENV_FILE", "").strip()
    if named:
        if not Path(named).is_file():
            raise ConfigurationError(f"JARVIS_ENV_FILE names {named}, which does not exist.")
        return Path(named)
    places = [Path(".env")]
    try:
        places.append(Path.home() / ".jarvis-trader" / ".env")
    except RuntimeError:  # A service without a user folder.
        pass
    return next((path for path in places if path.is_file()), None)


def environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The process's variables, with the settings file filling in what they leave out."""
    source = dict(os.environ if environ is None else environ)
    path = settings_file(source)
    return {**read_env_file(path), **source} if path else source
