"""Threads that always take the most urgent waiting task first."""

from __future__ import annotations

import itertools
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from enum import IntEnum
from typing import Any, TypeVar

from core.observability import carry

T = TypeVar("T")


class Priority(IntEnum):
    #: Somebody is waiting for exactly this answer.
    NOW = 0
    #: One of many answers in a longer piece of work that shows its progress.
    LATER = 1


class PriorityPool:
    def __init__(self, workers: int, name: str) -> None:
        self.workers = workers
        self._tasks: queue.PriorityQueue[tuple[int, int, tuple[Future[Any], Callable[[], Any]] | None]]
        self._tasks = queue.PriorityQueue()
        self._order = itertools.count()
        self._lock = threading.Lock()
        self._closed = False
        for n in range(workers):
            threading.Thread(target=self._work, name=f"{name}-{n}", daemon=True).start()

    @property
    def waiting(self) -> int:
        return self._tasks.qsize()

    def submit(self, priority: Priority, work: Callable[[], T]) -> Future[T]:
        future: Future[T] = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("The pool is closed.")
            self._tasks.put((priority, next(self._order), (future, carry(work))))
        return future

    def close(self) -> None:
        """Work that has begun finishes. Waiting work is cancelled."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        while True:
            try:
                _, _, task = self._tasks.get_nowait()
            except queue.Empty:
                break
            if task is not None:
                task[0].cancel()
        for _ in range(self.workers):
            self._tasks.put((-1, next(self._order), None))

    def _work(self) -> None:
        while True:
            _, _, task = self._tasks.get()
            if task is None:
                return
            future, work = task
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = work()
            except BaseException as exc:
                future.set_exception(exc)
            else:
                future.set_result(result)
            del task, future, work
