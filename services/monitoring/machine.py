"""How busy this computer is: processor, memory, disk, and the size of the database. Linux and Windows."""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from core.configuration.settings import Settings
from core.observability import get_logger

log = get_logger(__name__)


def _linux_memory() -> tuple[int, int]:
    fields = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines())
    return int(fields["MemTotal"].split()[0]) * 1024, int(fields["MemAvailable"].split()[0]) * 1024


def _linux_ticks() -> tuple[int, int]:
    """Processor time so far: all of it, and the part in which nothing was done."""
    ticks = [int(x) for x in Path("/proc/stat").read_text(encoding="ascii").splitlines()[0].split()[1:9]]
    return sum(ticks), ticks[3] + ticks[4]


def _windows_memory() -> tuple[int, int]:
    if sys.platform != "win32":
        raise OSError("not Windows")
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong)
            for name in ("total", "available", "total_page", "free_page", "total_virtual", "free_virtual", "extended")
        ]

    status = Status()
    status.length = ctypes.sizeof(Status)
    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Windows did not say how much memory there is.")
    return int(status.total), int(status.available)


def _own_memory() -> int:
    """Memory that this program keeps in RAM."""
    if sys.platform != "win32":
        return int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1]) * os.sysconf("SC_PAGE_SIZE")
    import ctypes

    class Counters(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [
            (name, ctypes.c_size_t) for name in ("peak", "now", "a", "b", "c", "d", "page", "peak_page")
        ]

    found = Counters()
    found.size = ctypes.sizeof(Counters)
    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    process = ctypes.c_void_p(kernel.GetCurrentProcess())
    if not kernel.K32GetProcessMemoryInfo(process, ctypes.byref(found), found.size):
        raise OSError("Windows did not say how much memory this program uses.")
    return int(found.now)


def usable_cores() -> int:
    """The processors this program may use, which can be fewer than the computer has."""
    if sys.platform == "win32":
        import ctypes

        kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        process = ctypes.c_void_p(kernel.GetCurrentProcess())
        allowed, present = ctypes.c_size_t(), ctypes.c_size_t()
        if kernel.GetProcessAffinityMask(process, ctypes.byref(allowed), ctypes.byref(present)) and allowed.value:
            return allowed.value.bit_count()
    elif hasattr(os, "sched_getaffinity"):  # macOS has no such thing.
        return len(os.sched_getaffinity(0)) or 1
    return os.cpu_count() or 1


def _windows_ticks() -> tuple[int, int]:
    if sys.platform != "win32":
        raise OSError("not Windows")
    import ctypes

    idle, kernel_time, user = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel_time), ctypes.byref(user)):
        raise OSError("Windows did not say how busy the processor is.")
    # The kernel's time contains the idle time.
    return int(kernel_time.value + user.value), int(idle.value)


_SHORTEST_SECONDS = 2.0


class _Processor:
    """How busy the processor was since the last question."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._now = now
        self._last: tuple[int, int] = (0, 0)
        self._read_at = 0.0
        self._busy: float | None = None

    def busy(self) -> float | None:
        with self._lock:
            # Two questions in the same moment have no time between them to measure.
            if self._busy is not None and self._now() - self._read_at < _SHORTEST_SECONDS:
                return self._busy
            try:
                now = _windows_ticks() if sys.platform == "win32" else _linux_ticks()
            except (OSError, ValueError, IndexError):
                return None
            whole, idle = now[0] - self._last[0], now[1] - self._last[1]
            if whole > 0:
                self._last, self._read_at = now, self._now()
                self._busy = max(0.0, min(1.0, 1.0 - idle / whole))
            return self._busy


_PROCESSOR = _Processor()


def resources(settings: Settings) -> dict[str, Any]:
    total = available = None
    try:
        total, available = _windows_memory() if sys.platform == "win32" else _linux_memory()
    except (OSError, KeyError, ValueError):
        log.debug("memory_figures_unavailable")
    own = None
    try:
        own = _own_memory()
    except (OSError, ValueError, IndexError):
        log.debug("own_memory_unavailable")
    folder = settings.storage_dir if settings.storage_dir.exists() else Path(".")
    disk = shutil.disk_usage(folder)
    size = None
    if settings.database_url.startswith("sqlite:///"):
        database = Path(make_url(settings.database_url).database or "")
        size = database.stat().st_size if database.exists() else None
    return {
        "cpu_count": usable_cores(),
        "cpu_busy": _PROCESSOR.busy(),
        "load_1m": os.getloadavg()[0] if hasattr(os, "getloadavg") else None,
        "memory_total_bytes": total,
        "memory_available_bytes": available,
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
        "database_bytes": size,
        "own_memory_bytes": own,
        "own_cpu_seconds": round(time.process_time(), 2),
        "threads": threading.active_count(),
    }
