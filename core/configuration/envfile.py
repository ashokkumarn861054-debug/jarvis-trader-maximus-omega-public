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


def environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The process's variables, with ``JARVIS_ENV_FILE`` (or ``.env``) filling in what they leave out."""
    source = dict(os.environ if environ is None else environ)
    named = source.get("JARVIS_ENV_FILE", "").strip()
    path = Path(named) if named else Path(".env")
    if path.is_file():
        return {**read_env_file(path), **source}
    if named:
        raise ConfigurationError(f"JARVIS_ENV_FILE names {named}, which does not exist.")
    return source
