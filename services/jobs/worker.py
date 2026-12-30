"""The background worker.

It runs inside the web server by default, or on its own with ``python -m apps.worker.main``. Each job holds a
lease, so running both, or several of either, never does the same work twice at once.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from core.exceptions import ApexError
from core.observability import METRICS, TRACE, get_logger, referenced
from services.jobs.leases import JobLeases

log = get_logger(__name__)


@dataclass(frozen=True)
class Job:
    """One repeated task. ``run`` returns a short description of what it did."""

    name: str
    every_seconds: float
    lease_seconds: float
    run: Callable[[], str]


class BackgroundWorker:
    def __init__(self, leases: JobLeases, jobs: Sequence[Job], *, tick_seconds: float = 5.0) -> None:
        self._leases = leases
        self._jobs = tuple(jobs)
        self._tick = tick_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_tick: float | None = None

    @property
    def jobs(self) -> tuple[Job, ...]:
        return self._jobs

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def seconds_since_tick(self) -> float | None:
        return None if self.last_tick is None else time.monotonic() - self.last_tick

    def run_due(self) -> dict[str, str]:
        """Run every job that is due now. One failing job never stops the others."""
        results: dict[str, str] = {}
        for job in self._jobs:
            if self._stop.is_set():
                break
            try:
                if not self._leases.acquire(job.name, lease_seconds=job.lease_seconds, every_seconds=job.every_seconds):
                    continue
            except Exception as exc:  # The database may be briefly unavailable; the next tick tries again.
                log.warning("job_lease_failed", extra={"job": job.name, "error": type(exc).__name__})
                METRICS.increment("job_runs_total", job=job.name, outcome="lease_failed")
                continue
            with referenced():
                ok, detail = self._run(job)
            METRICS.increment("job_runs_total", job=job.name, outcome="ok" if ok else "failed")
            results[job.name] = detail
            try:
                self._leases.release(job.name, ok=ok, detail=detail)
            except Exception as exc:  # The lease runs out by itself.
                log.warning("job_release_failed", extra={"job": job.name, "error": type(exc).__name__})
        return results

    @staticmethod
    def _run(job: Job) -> tuple[bool, str]:
        ok, detail, started = True, "", time.perf_counter()
        with METRICS.timer("job_duration_ms", job=job.name):
            try:
                detail = job.run()
            except ApexError as exc:
                ok, detail = False, exc.message
            except Exception as exc:
                ok, detail = False, type(exc).__name__
                log.exception("job_failed", extra={"job": job.name})
        took = (time.perf_counter() - started) * 1000.0
        TRACE.add("job", job.name, "ok" if ok else "failed", is_problem=not ok, duration_ms=took, detail=detail)
        return ok, detail

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.last_tick = time.monotonic()
            self.run_due()
            self._stop.wait(self._tick)

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="apex-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def run_forever(self) -> None:
        """Block until :meth:`stop` is called, for a process that does nothing else."""
        self._stop.clear()
        self._loop()
