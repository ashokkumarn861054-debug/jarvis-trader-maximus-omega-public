"""What only Windows offers: encryption for one user, start with Windows, voice typing, and process figures.

Every function works on other systems too, where it does nothing or says that it cannot.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Any

IS_WINDOWS = sys.platform == "win32"
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_NAME = "APEX-QUANTUM companion"


def _blob(function: str, data: bytes) -> bytes:
    """Calls ``CryptProtectData`` or its counterpart, which use a key that Windows keeps for the signed-in user."""
    if sys.platform != "win32":
        raise ValueError("Only Windows can encrypt or decrypt this.")
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    crypt: Any = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel: Any = ctypes.WinDLL("kernel32")
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    source = Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    result = Blob()
    never_ask = 0x1
    if not getattr(crypt, function)(ctypes.byref(source), None, None, None, None, never_ask, ctypes.byref(result)):
        raise ValueError("Windows could not encrypt or decrypt the key.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


def protect(data: bytes) -> bytes | None:
    return _blob("CryptProtectData", data) if IS_WINDOWS else None


def unprotect(data: bytes) -> bytes:
    return _blob("CryptUnprotectData", data)


# Start with Windows ---------------------------------------------------------------------------------------------


def start_command(root: Path) -> str:
    """What Windows runs at sign-in. The interpreter without a console window, if there is one."""
    python = Path(sys.executable)
    silent = python.with_name("pythonw.exe")
    return subprocess.list2cmdline([str(silent if silent.is_file() else python), str(root / "start.py"), "--companion"])


def starts_with_windows() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
            winreg.QueryValueEx(key, _NAME)
            return True
    except OSError:
        return False


def start_with_windows(on: bool, root: Path) -> bool:
    """Turned on or off only by the person. It is an entry for this user, so it needs no administrator."""
    if sys.platform != "win32":
        return False
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, _NAME, 0, winreg.REG_SZ, start_command(root))
        else:
            try:
                winreg.DeleteValue(key, _NAME)
            except FileNotFoundError:
                pass
    return on


# Voice typing ---------------------------------------------------------------------------------------------------


def toggle_voice_typing() -> bool:
    """Press Windows+H, which opens or closes the voice typing of Windows for the text field that has the focus.

    Windows shows its own microphone sign and does the listening. The companion never opens the microphone.
    """
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class Key(ctypes.Structure):
        _fields_ = [
            ("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
            ("extra", ctypes.c_size_t),
        ]  # fmt: skip

    class Either(ctypes.Union):
        # As large as the largest member, the mouse event.
        _fields_ = [("key", Key), ("room", ctypes.c_byte * 32)]

    class Event(ctypes.Structure):
        _fields_ = [("kind", wintypes.DWORD), ("body", Either)]

    left_windows, letter_h, up, keyboard = 0x5B, 0x48, 0x2, 1
    presses = ((left_windows, 0), (letter_h, 0), (letter_h, up), (left_windows, up))
    events = (Event * 4)(*(Event(keyboard, Either(key=Key(vk, 0, flags, 0, 0))) for vk, flags in presses))
    user: Any = ctypes.WinDLL("user32", use_last_error=True)
    return bool(user.SendInput(4, events, ctypes.sizeof(Event)) == 4)


# The process ------------------------------------------------------------------------------------------------------


def yield_to_other_programs() -> None:
    """Other programs go first, so the hologram never slows down the work on this computer."""
    if sys.platform == "win32":
        import ctypes

        kernel: Any = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()), 0x4000)
    else:
        os.nice(5)


def memory_mb() -> float | None:
    """Memory that this process keeps in RAM."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ("peak", "now", "a", "b", "c", "d", "page", "peak_page")
            ]

        found = Counters(size=ctypes.sizeof(Counters))
        kernel: Any = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        ok = kernel.K32GetProcessMemoryInfo(
            ctypes.c_void_p(kernel.GetCurrentProcess()), ctypes.byref(found), found.size
        )
        return round(found.now / 1e6, 1) if ok else None
    try:
        pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1e6, 1)
    except (OSError, ValueError, IndexError):
        return None
