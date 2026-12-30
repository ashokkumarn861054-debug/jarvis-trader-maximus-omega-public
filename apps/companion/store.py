"""The companion's own settings and key, in the folder of the application's data. Windows encrypts the key."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from apps.companion import windows


@dataclass
class Preferences:
    on_top: bool = True
    quiet: bool = False
    speak: bool = True
    identity: str = "jarvis"
    x: int | None = None
    y: int | None = None
    #: Whether the person was told where their speech goes.
    voice_agreed: bool = False
    #: A folder with your own pictures, named jarvis.png, ultron.png, optimus.png, and bumblebee.png.
    avatars: str = ""


class Store:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._settings, self._key = folder / "companion.json", folder / "companion.key"

    def _write(self, path: Path, text: str) -> None:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fresh = path.with_suffix(path.suffix + ".new")
        # Only the person may read it, from the first moment.
        with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(fresh, path)

    def preferences(self) -> Preferences:
        """The saved settings. A damaged file or an unknown entry does not stop the companion."""
        found = Preferences()
        try:
            saved = json.loads(self._settings.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return found
        if isinstance(saved, dict):
            for item in fields(Preferences):
                value = saved.get(item.name)
                default = getattr(found, item.name)
                if isinstance(value, int if default is None else type(default)):
                    setattr(found, item.name, value)
        return found

    def save(self, preferences: Preferences) -> None:
        self._write(self._settings, json.dumps(asdict(preferences), indent=1))

    def key(self) -> str | None:
        try:
            kept = json.loads(self._key.read_text(encoding="utf-8"))
            raw = base64.b64decode(kept["key"])
            return (windows.unprotect(raw) if kept["protected"] else raw).decode("utf-8")
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save_key(self, key: str | None) -> None:
        if key is None:
            self._key.unlink(missing_ok=True)
            return
        sealed = windows.protect(key.encode("utf-8"))
        raw = sealed if sealed is not None else key.encode("utf-8")
        self._write(self._key, json.dumps({"protected": sealed is not None, "key": base64.b64encode(raw).decode()}))
