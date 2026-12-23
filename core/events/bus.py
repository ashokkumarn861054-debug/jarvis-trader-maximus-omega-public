"""Typed Event-Driven Bus with fault isolation and observability metrics."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class DomainEvent:
    event_type: str
    payload: dict[str, Any]
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    event_id: str = field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:14]}")
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


EventHandler = Callable[[DomainEvent], None]


class EventBus:
    """In-process publish/subscribe event bus with per-subscriber fault isolation."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventHandler]] = defaultdict(list)
        self._history: list[DomainEvent] = []
        self._handler_errors: int = 0

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        self._subscribers[event_type].append(handler)

    def publish(self, event: DomainEvent) -> int:
        """Publish an event to matching subscribers; failing handlers are isolated."""
        self._history.append(event)
        if len(self._history) > 500:
            self._history = self._history[-500:]

        delivered = 0
        for key in (event.event_type, "*"):
            for handler in self._subscribers.get(key, ()):
                try:
                    handler(event)
                    delivered += 1
                except Exception:
                    self._handler_errors += 1
        return delivered

    @property
    def handler_errors(self) -> int:
        return self._handler_errors

    @property
    def recent_events(self) -> list[DomainEvent]:
        return list(self._history[-50:])
