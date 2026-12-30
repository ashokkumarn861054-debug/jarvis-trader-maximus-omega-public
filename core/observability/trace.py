"""What happened, step by step, under one reference.

Every request and every run of a background job has a reference. Each step it causes leaves one short note here with
that reference: a call to a price source, a model, a broker, or a news feed, the run of an agent, the new state of an
order, and an entry of the audit log. An error message shows the reference, and the System page lists its steps.

The notes stay in memory and are lost when the server stops. They hold names, durations, and outcomes, and never what
was asked or answered.
"""

from __future__ import annotations

import contextvars
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from core.observability.logging import redact, request_id_var

T = TypeVar("T")

_SIZE = 6_000
#: Failures have a list of their own, so that a busy hour does not push them out.
_PROBLEMS = 600
_DETAIL = 300
GOOD = "ok"


@dataclass(frozen=True, slots=True)
class Step:
    at: float
    reference: str | None
    kind: str
    name: str
    outcome: str
    is_problem: bool
    duration_ms: float | None
    detail: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "at": datetime.fromtimestamp(self.at, UTC).isoformat(timespec="milliseconds"),
            "reference": self.reference,
            "kind": self.kind,
            "name": self.name,
            "outcome": self.outcome,
            "is_problem": self.is_problem,
            "duration_ms": round(self.duration_ms, 1) if self.duration_ms is not None else None,
            "detail": self.detail,
        }


class TraceLog:
    """The newest steps, oldest first out."""

    def __init__(self, size: int = _SIZE, problems: int = _PROBLEMS, now: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._steps: deque[Step] = deque(maxlen=size)
        self._problems: deque[Step] = deque(maxlen=problems)
        self._now = now

    def add(
        self,
        kind: str,
        name: str,
        outcome: str = GOOD,
        *,
        is_problem: bool = False,
        duration_ms: float | None = None,
        detail: str | None = None,
    ) -> None:
        step = Step(
            self._now(), request_id_var.get(), kind, name[:120], outcome[:60], is_problem, duration_ms,
            redact(detail)[:_DETAIL] if detail else None,
        )  # fmt: skip
        with self._lock:
            self._steps.append(step)
            if is_problem:
                self._problems.append(step)

    def of(self, reference: str) -> list[dict[str, Any]]:
        """Every step that is still known under this reference, in the order in which they ended."""
        with self._lock:
            found = {s for s in (*self._problems, *self._steps) if s.reference == reference}
        return [s.as_dict() for s in sorted(found, key=lambda s: s.at)]

    def problems(self, *, limit: int = 50, kinds: Iterable[str] = ()) -> list[dict[str, Any]]:
        """The newest failures first."""
        wanted = frozenset(kinds)
        with self._lock:
            found = [s for s in reversed(self._problems) if not wanted or s.kind in wanted]
        return [s.as_dict() for s in found[:limit]]

    def share_failed(self, kind: str, seconds: float) -> tuple[int, int]:
        """How many steps of a kind there were in the last while, and how many of them failed."""
        since = self._now() - seconds
        with self._lock:
            recent = [s for s in self._steps if s.kind == kind and s.at >= since]
        return len(recent), sum(1 for s in recent if s.is_problem)

    def clear(self) -> None:
        with self._lock:
            self._steps.clear()
            self._problems.clear()


TRACE = TraceLog()


def new_reference() -> str:
    return uuid.uuid4().hex[:16]


@contextmanager
def referenced(reference: str | None = None) -> Iterator[str]:
    """Give the work inside a reference of its own, for work that no request began."""
    known = reference or new_reference()
    token = request_id_var.set(known)
    try:
        yield known
    finally:
        request_id_var.reset(token)


def carry(work: Callable[..., T]) -> Callable[..., T]:
    """The same function with today's reference, for a thread of a pool. Threads do not take it over by themselves."""
    context = contextvars.copy_context()

    def run(*args: Any, **kwargs: Any) -> T:
        # A context can be entered by one thread at a time, so every call gets a copy.
        return context.copy().run(work, *args, **kwargs)

    return run
