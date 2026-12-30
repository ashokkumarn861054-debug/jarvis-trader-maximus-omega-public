"""Pretend AI providers. They prove what the application does with an answer, not that a real model gives it."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from services.ai_gateway.contracts import AIProviderError, AIRequest, ModelSpec, RawReply


class FakeProvider:
    """Answers what a test tells it to, and counts the calls."""

    paid = True

    def __init__(self, name: str, act: Callable[[AIRequest], RawReply], *, configured: bool = True) -> None:
        self.id, self.title, self._act, self._configured = name, name.title(), act, configured
        self.calls: list[AIRequest] = []

    def configured(self) -> bool:
        return self._configured

    def not_configured_reason(self) -> str:
        return "No key."

    def complete(self, request: AIRequest, model: ModelSpec, effort: str) -> RawReply:
        self.calls.append(request)
        return self._act(request)

    def close(self) -> None: ...


class Time:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
        self.seconds = 0.0

    def forward(self, seconds: float) -> None:
        self.seconds += seconds
        self.now += timedelta(seconds=seconds)


def says(
    text: str | Callable[[AIRequest], str], tokens: tuple[int, int] = (1_000, 500), model: str = "claude-opus-5-6"
) -> Callable[[AIRequest], RawReply]:
    return lambda request: RawReply(text if isinstance(text, str) else text(request), model, *tokens)


def fails(kind: str) -> Callable[[AIRequest], RawReply]:
    def act(request: AIRequest) -> RawReply:
        raise AIProviderError(kind, f"{kind} happened")

    return act
