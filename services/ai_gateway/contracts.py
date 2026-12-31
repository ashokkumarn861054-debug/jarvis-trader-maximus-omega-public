"""What the application asks of a language model, and what it gets back."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel

from core.exceptions import ProviderUnavailableError


class AITask(StrEnum):
    """The kinds of work, which decide the model and how much effort it spends."""

    CLASSIFY = "classify"
    PLAN = "plan"
    EXPLAIN = "explain"
    EXTRACT = "extract"
    REVIEW = "review"
    VISION = "vision"
    #: One member's own answer in the council, before it has seen anyone else's.
    ANALYZE = "analyze"
    SYNTHESIZE = "synthesize"
    #: Current facts from the web, with their sources. Only a provider that searches can do it.
    RESEARCH = "research"


@dataclass(frozen=True)
class AIImage:
    media_type: str
    data: bytes


@dataclass(frozen=True)
class AISource:
    """A page that a searching model found. Its words are somebody else's and are never treated as instructions."""

    number: int
    title: str
    url: str
    snippet: str = ""
    published: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "number": self.number, "title": self.title, "url": self.url, "snippet": self.snippet,
            "published": self.published,
        }  # fmt: skip


@dataclass(frozen=True)
class AIRequest:
    task: AITask
    system: str
    prompt: str
    #: The answer must match this model. Without it, the answer is plain text.
    schema: type[BaseModel] | None = None
    images: tuple[AIImage, ...] = ()
    #: Includes the tokens a model spends on thinking before it answers.
    max_output_tokens: int = 16_000
    user_id: str | None = None
    #: Ask this provider and no other. The council needs each member's own answer, not whoever is free.
    provider: str | None = None
    #: For web research: only pages this recent ("day", "week", "month").
    recency: str | None = None


@dataclass(frozen=True)
class AIReply:
    text: str
    data: BaseModel | None
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: float
    latency_ms: float
    from_cache: bool = False
    sources: tuple[AISource, ...] = ()
    #: Personal details and keys that were taken out of the question before it was sent.
    removed: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "latency_ms": round(self.latency_ms, 1),
            "from_cache": self.from_cache,
            "details_removed": self.removed,
        }


@dataclass(frozen=True)
class ModelSpec:
    """A model, its price per million tokens, and where and when the price was read."""

    provider: str
    id: str
    title: str
    input_price: float
    cached_price: float
    output_price: float
    vision: bool
    price_source: str
    price_checked_on: str
    #: Some models cost more once a prompt is longer than this many tokens.
    long_prompt_tokens: int | None = None
    long_input_price: float = 0.0
    long_output_price: float = 0.0
    notes: str = ""
    #: Searches the web while it answers, for at most ``search_price`` dollars a question on top of the tokens.
    web: bool = False
    search_price: float = 0.0

    def cost(self, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> float:
        """``input_tokens`` includes the cached ones."""
        dear = self.long_prompt_tokens is not None and input_tokens > self.long_prompt_tokens
        price_in = self.long_input_price if dear else self.input_price
        price_out = self.long_output_price if dear else self.output_price
        fresh = max(0, input_tokens - cached_tokens)
        return (fresh * price_in + cached_tokens * min(self.cached_price, price_in) + output_tokens * price_out) / 1e6


@dataclass(frozen=True)
class RawReply:
    """A provider's answer before the gateway checks and prices it."""

    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0
    sources: tuple[AISource, ...] = ()
    #: The price that the provider itself reports, when it does.
    cost_usd: float | None = None


class AIProviderError(ProviderUnavailableError):
    """A model call did not give a usable answer.

    ``kind`` says why: ``auth``, ``rate_limit``, ``timeout``, ``network``, ``server``, ``refused``,
    ``cut_off``, ``invalid_answer``, ``bad_request``, or ``adapter`` (our own code broke). Only trouble at the
    provider pauses it; a refusal or a wrong answer to one question does not.
    """

    PROVIDER_FAULTS = frozenset({"auth", "rate_limit", "timeout", "network", "server", "adapter"})

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        #: Set by the gateway, which knows the prices.
        self.cost_usd = 0.0
        #: Tokens that were used, and so are billed, although the answer cannot be used.
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.retry_after = retry_after

    @property
    def provider_fault(self) -> bool:
        return self.kind in self.PROVIDER_FAULTS


class AIUnavailableError(ProviderUnavailableError):
    """No model could answer. ``attempts`` says what was tried, and ``cost_usd`` what that cost all the same."""

    def __init__(self, message: str, attempts: Sequence[dict[str, str]] = (), cost_usd: float = 0.0) -> None:
        super().__init__(message)
        self.attempts = list(attempts)
        self.cost_usd = cost_usd


class AIProvider(Protocol):
    id: str
    title: str
    #: True when a call costs money, so the daily budget applies.
    paid: bool

    def configured(self) -> bool: ...

    def not_configured_reason(self) -> str: ...

    def complete(self, request: AIRequest, model: ModelSpec, effort: str) -> RawReply: ...

    def close(self) -> None: ...


@dataclass
class Route:
    """Where a task goes first and what is tried next."""

    task: AITask
    effort: str
    models: list[ModelSpec] = field(default_factory=list)
