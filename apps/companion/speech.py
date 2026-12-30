"""Reads answers aloud with the voices of Windows. They work on this computer and send nothing anywhere."""

from __future__ import annotations

import base64
import re
import shutil
from contextlib import suppress

from PySide6.QtCore import QObject, QProcess, Signal

from apps.companion.windows import IS_WINDOWS

# The text comes through the input and never as a part of the command, so nothing in an answer can run as code.
_SCRIPT = """
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding $false
$text = [Console]::In.ReadToEnd()
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
$wanted = $voice.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'en-*' }
$near = $wanted | Where-Object { $_.VoiceInfo.Culture.Name -eq 'en-IN' } | Select-Object -First 1
if (-not $near) { $near = $wanted | Select-Object -First 1 }
if ($near) { $voice.SelectVoice($near.VoiceInfo.Name) }
if ($env:APEX_COMPANION_SILENT) { $voice.SetOutputToNull() }
Register-ObjectEvent $voice SpeakProgress -SourceIdentifier word | Out-Null
Register-ObjectEvent $voice SpeakCompleted -SourceIdentifier done | Out-Null
[Console]::Out.WriteLine('start'); [Console]::Out.Flush()
$voice.SpeakAsync($text) | Out-Null
while ($true) {
  $event = Wait-Event
  Remove-Event -EventIdentifier $event.EventIdentifier
  if ($event.SourceIdentifier -eq 'done') { break }
  [Console]::Out.WriteLine('word'); [Console]::Out.Flush()
}
"""


def speakable(text: str, sentences: int = 5) -> str:
    """An answer as a person would read it out: signs become words, and a long one is cut."""
    plain = re.sub(r"\b([A-Z&]{2,})\.(NS|BO)\b", r"\1", re.sub(r"(?m)^- ", "", text))
    for sign, word in (
        ("₹", "rupees "),
        ("$", "dollars "),
        ("%", " percent"),
        ("▲", ""),
        ("▼", ""),
        ("▬", ""),
        ("•", ""),
    ):
        plain = plain.replace(sign, word)
    parts = [s for s in re.split(r"(?<=[.!?])\s+", " ".join(plain.split())) if s]
    return " ".join([*parts[:sentences], "The rest is on the screen."] if len(parts) > sentences else parts)


class Voice(QObject):
    """One sentence group at a time. Stopping is immediate, because the speaking program is simply ended."""

    started = Signal()
    word = Signal()
    finished = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._program = shutil.which("powershell") if IS_WINDOWS else None
        self._process: QProcess | None = None

    @property
    def available(self) -> bool:
        return self._program is not None

    @property
    def speaking(self) -> bool:
        return self._process is not None

    def say(self, text: str) -> bool:
        self.stop()
        if not self._program or not text.strip():
            return False
        process = QProcess(self)
        command = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
        process.readyReadStandardOutput.connect(lambda: self._heard(process))
        process.finished.connect(lambda *_: self._ended(process))
        process.errorOccurred.connect(lambda *_: self._ended(process))
        self._process = process
        process.start(
            self._program, ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", command]
        )
        process.write(text.encode("utf-8"))
        process.closeWriteChannel()
        return True

    def _heard(self, process: QProcess) -> None:
        for line in bytes(process.readAllStandardOutput().data()).decode("ascii", "ignore").split():
            if process is self._process:
                (self.started if line == "start" else self.word).emit()

    def _ended(self, process: QProcess) -> None:
        if process is self._process:
            self._process = None
            self.finished.emit()
        with suppress(RuntimeError):  # it is gone already when the whole companion ends
            process.deleteLater()

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.kill()
            self.finished.emit()
