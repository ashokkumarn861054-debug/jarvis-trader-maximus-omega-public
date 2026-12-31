"""One order at a time for each account, within this process. Between processes the database row lock does the same."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from core.exceptions import ConflictError


class AccountLocks:
    def __init__(self) -> None:
        self._locks: dict[str, threading.RLock] = {}
        self._guard = threading.Lock()

    def _lock(self, account_id: str) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(account_id, threading.RLock())

    @contextmanager
    def hold(self, account_id: str, timeout: float = 30.0) -> Iterator[None]:
        lock = self._lock(account_id)
        if not lock.acquire(timeout=timeout):
            raise ConflictError("This account is busy with another request. Try again in a moment.")
        try:
            yield
        finally:
            lock.release()
