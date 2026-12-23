"""Provider-independent AI Reasoning Gateway with HTTPX adapters, circuit breaker, budget & fallback."""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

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
    latency_ms: float = 0.0
    degraded_mode: bool = False


class AIProviderAdapter(Protocol):
    name: str
    model: str

    def is_configured(self) -> bool: ...

    def synthesize_trade_narrative(self, context: dict[str, Any], prompt_version: str) -> AIResponse: ...


class DeterministicLocalAdapter:
    """Zero-cost deterministic synthesis adapter (always available, never fabricates remote calls)."""

    name = "deterministic_local"
    model = "jarvis-rule-synthesizer-v3"

    def is_configured(self) -> bool:
        return True

    def synthesize_trade_narrative(self, context: dict[str, Any], prompt_version: str) -> AIResponse:
        t0 = time.perf_counter()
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
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            degraded_mode=False,
        )


class HTTPExternalAIAdapter:
    """Real HTTPX adapter for OpenAI/Anthropic/Gemini/Ollama endpoints with injectable transport."""

    def __init__(
        self,
        *,
        name: str,
        model: str,
        endpoint: str,
        api_key: str | None,
        cost_per_1k_tokens: float = 0.0005,
        timeout_seconds: float = 8.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self.endpoint = endpoint
        self._api_key = api_key
        self.cost_per_1k_tokens = cost_per_1k_tokens
        self.timeout_seconds = timeout_seconds
        self._client = client

    def is_configured(self) -> bool:
        return bool(self._api_key) if self.name != "ollama" else bool(self.endpoint)

    def _build_request(self, context: dict[str, Any], prompt_version: str) -> tuple[dict[str, str], dict[str, Any]]:
        prompt = (
            f"PromptVersion={prompt_version}. Produce concise JSON with keys 'summary' and "
            f"'alternative_scenario' grounded strictly in: {json.dumps(context, default=str)}"
        )
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.name == "openai":
            headers["Authorization"] = f"Bearer {self._api_key}"
            body: dict[str, Any] = {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
            }
        elif self.name == "anthropic":
            headers["x-api-key"] = str(self._api_key)
            headers["anthropic-version"] = "2023-06-01"
            body = {
                "model": self.model,
                "max_tokens": 300,
                "messages": [{"role": "user", "content": prompt}],
            }
        elif self.name == "gemini":
            headers["x-goog-api-key"] = str(self._api_key)
            body = {"contents": [{"parts": [{"text": prompt}]}]}
        else:  # ollama local
            body = {"model": self.model, "prompt": prompt, "stream": False}
        return headers, body

    def synthesize_trade_narrative(self, context: dict[str, Any], prompt_version: str) -> AIResponse:
        if not self.is_configured():
            raise ProviderUnavailableError(f"Provider '{self.name}' requires valid API credentials before invocation.")
        headers, body = self._build_request(context, prompt_version)
        t0 = time.perf_counter()
        try:
            if self._client is not None:
                resp = self._client.post(self.endpoint, headers=headers, json=body, timeout=self.timeout_seconds)
            else:
                resp = httpx.post(self.endpoint, headers=headers, json=body, timeout=self.timeout_seconds)
            if resp.status_code == 429:
                raise ProviderUnavailableError(f"Provider '{self.name}' rate limited (HTTP 429).")
            resp.raise_for_status()
            data = resp.json()
        except ProviderUnavailableError:
            raise
        except Exception as exc:
            raise ProviderUnavailableError(f"Provider '{self.name}' request failed: {exc}") from exc

        text = ""
        tokens = 0
        if self.name == "openai":
            text = str(data.get("choices", [{}])[0].get("message", {}).get("content", ""))
            tokens = int(data.get("usage", {}).get("total_tokens", 120))
        elif self.name == "anthropic":
            text = str(data.get("content", [{}])[0].get("text", ""))
            tokens = int(data.get("usage", {}).get("output_tokens", 120))
        elif self.name == "gemini":
            cands = data.get("candidates", [{}])
            parts = cands[0].get("content", {}).get("parts", [{}]) if cands else [{}]
            text = str(parts[0].get("text", ""))
            tokens = int(data.get("usageMetadata", {}).get("totalTokenCount", 120))
        else:
            text = str(data.get("response", ""))
            tokens = int(data.get("eval_count", 80))

        summary = text.strip() or f"{self.name} returned empty content."
        alt = "Monitor invalidation level and revert to WAIT if structure breaks."
        with contextlib.suppress(json.JSONDecodeError, ValueError):
            parsed = json.loads(summary)
            if isinstance(parsed, dict):
                summary = str(parsed.get("summary", summary))
                alt = str(parsed.get("alternative_scenario", alt))

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        cost = round((tokens / 1000.0) * self.cost_per_1k_tokens, 6)
        return AIResponse(
            provider=self.name,
            model=self.model,
            prompt_version=prompt_version,
            summary=summary,
            alternative_scenario=alt,
            estimated_tokens=tokens,
            estimated_cost_usd=cost,
            latency_ms=latency_ms,
            degraded_mode=False,
        )


@dataclass
class AIGateway:
    """Routes AI synthesis tasks with fallback, circuit breaker, and daily budget tracking."""

    settings: Settings
    prompt_version: str = "omega-3.1.0-narrative-v1"
    daily_spend_usd: float = 0.0
    total_tokens_used: int = 0
    _adapters: dict[str, AIProviderAdapter] = field(default_factory=dict)
    _failure_counts: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._adapters = {
            "deterministic_local": DeterministicLocalAdapter(),
            "openai": HTTPExternalAIAdapter(
                name="openai",
                model="gpt-4o-mini",
                endpoint="https://api.openai.com/v1/chat/completions",
                api_key=self.settings.openai_api_key,
                cost_per_1k_tokens=0.00015,
            ),
            "anthropic": HTTPExternalAIAdapter(
                name="anthropic",
                model="claude-3-5-sonnet-latest",
                endpoint="https://api.anthropic.com/v1/messages",
                api_key=self.settings.anthropic_api_key,
                cost_per_1k_tokens=0.003,
            ),
            "gemini": HTTPExternalAIAdapter(
                name="gemini",
                model="gemini-2.5-pro",
                endpoint="https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent",
                api_key=self.settings.gemini_api_key,
                cost_per_1k_tokens=0.00125,
            ),
            "ollama": HTTPExternalAIAdapter(
                name="ollama",
                model="llama3.2:3b",
                endpoint=f"{self.settings.ollama_base_url.rstrip('/')}/api/generate",
                api_key=None,
                cost_per_1k_tokens=0.0,
            ),
        }

    def register_adapter(self, name: str, adapter: AIProviderAdapter) -> None:
        """Allow dependency injection of custom/test adapters."""
        self._adapters[name] = adapter

    def provider_status(self) -> list[dict[str, Any]]:
        statuses: list[dict[str, Any]] = []
        for name, adapter in self._adapters.items():
            statuses.append(
                {
                    "provider": name,
                    "model": adapter.model,
                    "configured": adapter.is_configured(),
                    "requires_credentials": name not in ("deterministic_local", "ollama"),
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
