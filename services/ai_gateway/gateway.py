"""Provider-independent AI Reasoning Gateway with routing, budget controls, and graceful fallback."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from core.configuration.settings import Settings
from core.exceptions import ProviderUnavailableError


@dataclass
class AIResponse:
    provider: str
    model: str
    prompt_version: str
    summary: str
    alternative_scenario: str
    estimated_tokens: int = 0
    estimated_cost_usd: float = 0.0
    degraded_mode: bool = False


class AIProviderAdapter(Protocol):
    name: str
    model: str

    def is_configured(self) -> bool: ...

    def synthesize_trade_narrative(self, context: dict[str, Any], prompt_version: str) -> AIResponse: ...


class DeterministicLocalAdapter:
    """Zero-cost deterministic synthesis adapter (always available, never fabricates remote calls)."""

    name = "deterministic_local"
    model = "jarvis-rule-synthesizer-v2"

    def is_configured(self) -> bool:
        return True

    def synthesize_trade_narrative(self, context: dict[str, Any], prompt_version: str) -> AIResponse:
        direction = context.get("direction", "WAIT")
        instrument = context.get("instrument", "UNKNOWN")
        timeframe = context.get("timeframe", "UNKNOWN")
        trend = context.get("trend", "ambiguous")
        missing = context.get("missing_information", [])

        if direction in ("WAIT", "NO TRADE"):
            summary = (
                f"Deterministic synthesis for {instrument} ({timeframe}): decision is {direction} "
                f"because market trend is '{trend}' and required confluence or verified data is incomplete."
            )
            if missing:
                summary += f" Missing elements: {', '.join(missing[:3])}."
            alt = (
                "Re-evaluate only after verified OHLCV data, clear swing structure, and a confirmed "
                "close beyond the nearest key level are present."
            )
        else:
            summary = (
                f"Deterministic synthesis for {instrument} ({timeframe}): {direction} bias supported by "
                f"'{trend}' structure and aligned quantitative indicators. Execute only on confirmation."
            )
            alt = "If price violates the invalidation level before confirmation, discard this setup and revert to WAIT."

        return AIResponse(
            provider=self.name,
            model=self.model,
            prompt_version=prompt_version,
            summary=summary,
            alternative_scenario=alt,
            estimated_tokens=0,
            estimated_cost_usd=0.0,
            degraded_mode=False,
        )


class ExternalProviderStubAdapter:
    """Honest adapter for external paid/local providers; reports missing credentials cleanly."""

    def __init__(self, name: str, model: str, api_key: str | None) -> None:
        self.name = name
        self.model = model
        self._api_key = api_key

    def is_configured(self) -> bool:
        return bool(self._api_key)

    def synthesize_trade_narrative(self, context: dict[str, Any], prompt_version: str) -> AIResponse:
        if not self.is_configured():
            raise ProviderUnavailableError(f"Provider '{self.name}' requires valid API credentials before invocation.")
        raise ProviderUnavailableError(
            f"Provider '{self.name}' live network call is disabled in offline/sandbox verification mode."
        )


@dataclass
class AIGateway:
    """Routes AI synthesis tasks with fallback, circuit breaker, and daily budget tracking."""

    settings: Settings
    prompt_version: str = "omega-2.0.0-narrative-v1"
    daily_spend_usd: float = 0.0
    total_tokens_used: int = 0
    _adapters: dict[str, AIProviderAdapter] = field(default_factory=dict)
    _failure_counts: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._adapters = {
            "deterministic_local": DeterministicLocalAdapter(),
            "openai": ExternalProviderStubAdapter("openai", "gpt-4o-mini", self.settings.openai_api_key),
            "anthropic": ExternalProviderStubAdapter("anthropic", "claude-3-5-sonnet", self.settings.anthropic_api_key),
            "gemini": ExternalProviderStubAdapter("gemini", "gemini-2.5-pro", self.settings.gemini_api_key),
        }

    def provider_status(self) -> list[dict[str, Any]]:
        statuses: list[dict[str, Any]] = []
        for name, adapter in self._adapters.items():
            statuses.append(
                {
                    "provider": name,
                    "model": adapter.model,
                    "configured": adapter.is_configured(),
                    "requires_credentials": name != "deterministic_local",
                    "circuit_open": self._failure_counts.get(name, 0) >= 3,
                }
            )
        return statuses

    def synthesize(self, context: dict[str, Any], preferred_provider: str | None = None) -> AIResponse:
        if self.daily_spend_usd >= self.settings.ai_daily_budget_usd:
            resp = self._adapters["deterministic_local"].synthesize_trade_narrative(context, self.prompt_version)
            resp.degraded_mode = True
            return resp

        target = preferred_provider or self.settings.ai_primary_provider
        if target in self._adapters and self._failure_counts.get(target, 0) < 3:
            try:
                resp = self._adapters[target].synthesize_trade_narrative(context, self.prompt_version)
                self.daily_spend_usd += resp.estimated_cost_usd
                self.total_tokens_used += resp.estimated_tokens
                self._failure_counts[target] = 0
                return resp
            except ProviderUnavailableError:
                self._failure_counts[target] = self._failure_counts.get(target, 0) + 1

        fallback = self._adapters["deterministic_local"].synthesize_trade_narrative(context, self.prompt_version)
        fallback.degraded_mode = target != "deterministic_local"
        return fallback
