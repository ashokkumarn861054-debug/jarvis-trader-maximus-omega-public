"""Chooses a model for each task, keeps to the daily budget, and tries the next one when a call fails."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select

from core.configuration.settings import Settings
from core.observability import METRICS, TRACE, get_logger
from infrastructure.database.models import AIUsageRecord
from infrastructure.database.session import DatabaseManager
from services.ai_gateway.anthropic_provider import AnthropicProvider
from services.ai_gateway.catalog import EFFORT, FIRST_FOR, model_for
from services.ai_gateway.contracts import (
    AIProvider,
    AIProviderError,
    AIReply,
    AIRequest,
    AITask,
    AIUnavailableError,
    ModelSpec,
    RawReply,
    Route,
)
from services.ai_gateway.http_providers import GeminiProvider, OllamaProvider, OpenAIProvider, PerplexityProvider
from services.ai_gateway.identities import BY_PROVIDER
from services.ai_gateway.redaction import redact
from services.market_data.providers.base import CircuitBreaker

log = get_logger(__name__)

LOCAL = "deterministic_local"
_CACHE_SIZE = 256
_CACHE_SECONDS = 600.0


def default_providers(settings: Settings) -> dict[str, AIProvider]:
    timeout = settings.ai_timeout_seconds
    return {
        "anthropic": AnthropicProvider(settings.anthropic_api_key, timeout),
        "openai": OpenAIProvider(settings.openai_api_key, timeout),
        "gemini": GeminiProvider(settings.gemini_api_key, timeout),
        "perplexity": PerplexityProvider(settings.perplexity_api_key, timeout),
        "ollama": OllamaProvider(settings.ollama_base_url, timeout, enabled=settings.ai_primary_provider == "ollama"),
    }


class AIGateway:
    def __init__(
        self,
        settings: Settings,
        db: DatabaseManager,
        *,
        providers: Mapping[str, AIProvider] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._db = db
        self._providers = dict(default_providers(settings) if providers is None else providers)
        self._clock = clock
        self._monotonic = monotonic
        self._breakers = {name: CircuitBreaker(3, 60.0, clock=monotonic) for name in self._providers}
        self._last_error: dict[str, str] = {}
        self._last_success: dict[str, datetime] = {}
        self._cache: OrderedDict[str, tuple[float, AIReply]] = OrderedDict()
        self._lock = threading.Lock()
        self._reserved = 0.0

    # Choosing ------------------------------------------------------------------------------------------------

    def _chosen_model(self, provider: str) -> str | None:
        return {
            "anthropic": self._settings.anthropic_model,
            "openai": self._settings.openai_model,
            "gemini": self._settings.gemini_model,
            "perplexity": self._settings.perplexity_model,
            "ollama": self._settings.ollama_model,
        }.get(provider)

    def configured(self, provider: str) -> bool:
        return provider in self._providers and self._providers[provider].configured()

    def route(self, task: AITask, only: str | None = None) -> Route:
        """The models for a task, best first. Nothing is chosen when only the local rules are configured."""
        able = FIRST_FOR[task]
        first = self._settings.ai_primary_provider
        order = [only] if only else [*([first] if first in able else []), *able]
        names = [n for n in dict.fromkeys(order) if self.configured(n)]
        return Route(task, EFFORT[task], [model_for(n, task, self._chosen_model(n)) for n in names])

    @property
    def available(self) -> bool:
        """Whether any model can plan and write. A provider that only searches the web cannot."""
        return bool(self.route(AITask.EXPLAIN).models)

    # Budget --------------------------------------------------------------------------------------------------

    def _today(self) -> str:
        return self._clock().strftime("%Y-%m-%d")

    def spent_today(self) -> float:
        with self._db.read_session() as db:
            total = db.execute(
                select(func.coalesce(func.sum(AIUsageRecord.cost_usd), 0.0)).where(AIUsageRecord.day == self._today())
            ).scalar_one()
        return float(total)

    def _reserve(self, amount: float) -> bool:
        """Set the most a call can cost aside first, so that calls at the same time cannot overspend together."""
        with self._lock:
            if self.spent_today() + self._reserved + amount > self._settings.ai_daily_budget_usd:
                return False
            self._reserved += amount
            return True

    def _release(self, amount: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - amount)

    @staticmethod
    def _worst_cost(request: AIRequest, model: ModelSpec) -> float:
        # Three characters a token is a careful guess for English, and an image is at most about 5,000 tokens.
        prompt = (len(request.system) + len(request.prompt)) // 3 + 5_000 * len(request.images)
        # A search puts the pages it found into the question.
        prompt += 40_000 if model.web else 0
        return model.cost(prompt, request.max_output_tokens) + model.search_price

    def worst_cost(self, request: AIRequest) -> float:
        """The most that the first model for this request could cost. It is zero for a model on this computer."""
        models = self.route(request.task, request.provider).models
        if not models or not self._providers[models[0].provider].paid:
            return 0.0
        return self._worst_cost(request, models[0])

    # Calling -------------------------------------------------------------------------------------------------

    @staticmethod
    def _cache_key(request: AIRequest, model: ModelSpec) -> str:
        """Every part of the question counts, so two instruments can never share an answer."""
        schema = json.dumps(request.schema.model_json_schema(), sort_keys=True) if request.schema else ""
        parts = [
            request.user_id or "", model.provider, model.id, request.task.value, request.system, request.prompt,
            request.recency or "",
        ]  # fmt: skip
        digest = hashlib.sha256()
        for part in [*(p.encode() for p in (*parts, schema)), *(i.data for i in request.images)]:
            digest.update(len(part).to_bytes(8, "big") + part)
        return digest.hexdigest()

    def _cached(self, key: str) -> AIReply | None:
        with self._lock:
            found = self._cache.get(key)
            if found is None or self._monotonic() - found[0] > _CACHE_SECONDS:
                self._cache.pop(key, None)
                return None
            self._cache.move_to_end(key)
            return replace(found[1], from_cache=True, cost_usd=0.0, latency_ms=0.0)

    def complete(self, request: AIRequest) -> AIReply:
        """The first usable answer, or ``AIUnavailableError`` with what was tried."""
        route = self.route(request.task, request.provider)
        attempts: list[dict[str, str]] = []
        original, wasted = request, 0.0
        for model in route.models:
            # Nothing personal leaves this computer. A model that runs here may see it.
            request, removed = (
                self._without_details(original) if self._providers[model.provider].paid else (original, 0)
            )
            if request.images and not model.vision:
                attempts.append({"provider": model.provider, "outcome": "This model cannot read images."})
                continue
            key = self._cache_key(request, model)
            kept = self._cached(key)
            if kept is not None:
                METRICS.increment("ai_cache_hits_total", task=request.task.value)
                return replace(kept, removed=removed)
            if not self._breakers[model.provider].allow():
                attempts.append({"provider": model.provider, "outcome": "Paused after repeated errors."})
                continue
            try:
                reply = replace(self._call(request, model, route.effort), removed=removed)
            except AIProviderError as exc:
                attempts.append({"provider": model.provider, "outcome": exc.message})
                wasted += exc.cost_usd
                continue
            with self._lock:
                self._cache[key] = (self._monotonic(), reply)
                while len(self._cache) > _CACHE_SIZE:
                    self._cache.popitem(last=False)
            return reply
        if not route.models and request.provider and request.provider in self._providers:
            raise AIUnavailableError(self._providers[request.provider].not_configured_reason())
        if not route.models:
            raise AIUnavailableError("No AI model is set up. The application's fixed rules are used instead.")
        if request.provider and attempts:
            raise AIUnavailableError(attempts[-1]["outcome"], attempts, wasted)
        raise AIUnavailableError("No AI model could answer.", attempts, wasted)

    @staticmethod
    def _without_details(request: AIRequest) -> tuple[AIRequest, int]:
        system, first = redact(request.system)
        prompt, second = redact(request.prompt)
        return replace(request, system=system, prompt=prompt), first + second

    @staticmethod
    def _ask(provider: AIProvider, request: AIRequest, model: ModelSpec, effort: str) -> RawReply:
        try:
            return provider.complete(request, model, effort)
        except AIProviderError:
            raise
        except Exception as exc:  # one adapter that breaks must not take the question with it
            log.error("ai_adapter_broke", extra={"provider": model.provider, "error": type(exc).__name__})
            raise AIProviderError(
                "adapter", f"{model.title} answered in a form that this program does not know."
            ) from exc  # fmt: skip

    def _call(self, request: AIRequest, model: ModelSpec, effort: str) -> AIReply:
        provider = self._providers[model.provider]
        breaker = self._breakers[model.provider]
        worst = self._worst_cost(request, model) if provider.paid else 0.0
        if provider.paid and not self._reserve(worst):
            breaker.release()
            raise AIProviderError(
                "budget",
                f"Today's AI budget of ${self._settings.ai_daily_budget_usd:g} does not cover another call to "
                f"{model.title}.",
            )
        started = self._monotonic()
        status, used_in, used_out, cost = "ok", 0, 0, 0.0
        why: str | None = None
        try:
            raw = self._ask(provider, request, model, effort)
            used_in, used_out = raw.input_tokens, raw.output_tokens
            # A fallback inside the provider can answer with another model, which has its own price.
            served = model if raw.model.startswith(model.id) else model_for(model.provider, request.task, raw.model)
            cost = served.cost(used_in, used_out, raw.cached_tokens) if raw.cost_usd is None else raw.cost_usd
            data = None
            if request.schema is not None:
                try:
                    data = request.schema.model_validate_json(raw.text)
                except ValidationError as exc:
                    raise AIProviderError(
                        "invalid_answer", f"{model.title}'s answer did not have the required form.",
                        input_tokens=used_in, output_tokens=used_out,
                    ) from exc  # fmt: skip
            breaker.record_success()
            self._last_success[model.provider] = self._clock()
            return AIReply(
                text=raw.text, data=data, provider=model.provider, model=raw.model, input_tokens=used_in,
                output_tokens=used_out, cached_tokens=raw.cached_tokens, cost_usd=cost,
                latency_ms=(self._monotonic() - started) * 1000.0, sources=raw.sources,
            )  # fmt: skip
        except AIProviderError as exc:
            status, why = exc.kind, exc.message
            used_in, used_out = max(used_in, exc.input_tokens), max(used_out, exc.output_tokens)
            exc.cost_usd = cost = max(cost, model.cost(used_in, used_out))
            self._last_error[model.provider] = exc.message
            if exc.provider_fault:
                breaker.record_failure(exc.retry_after)
            else:
                breaker.record_success()
            log.warning("ai_call_failed", extra={"provider": model.provider, "model": model.id, "kind": exc.kind})
            raise
        finally:
            elapsed = (self._monotonic() - started) * 1000.0
            TRACE.add(
                "model", f"{model.id} for {request.task.value}", status, is_problem=status != "ok",
                duration_ms=elapsed, detail=why,
            )  # fmt: skip
            self._record(request, model, status, used_in, used_out, cost, elapsed)
            if provider.paid:
                self._release(worst)

    def _record(
        self, request: AIRequest, model: ModelSpec, status: str, used_in: int, used_out: int, cost: float, ms: float
    ) -> None:
        METRICS.increment("ai_calls_total", provider=model.provider, task=request.task.value, status=status)
        METRICS.observe_ms("ai_call_duration_ms", ms, provider=model.provider)
        with self._db.session() as db:
            db.add(
                AIUsageRecord(
                    id=f"ai_{uuid.uuid4().hex[:20]}",
                    user_id=request.user_id,
                    day=self._today(),
                    provider=model.provider,
                    model=model.id,
                    task=request.task.value,
                    status=status,
                    input_tokens=used_in,
                    output_tokens=used_out,
                    cost_usd=cost,
                    latency_ms=ms,
                    created_at=self._clock(),
                )  # fmt: skip
            )

    # Reporting -----------------------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """What is set up and what it has cost. "Working" means a call succeeded since the application started."""
        providers = []
        for name, provider in self._providers.items():
            configured = provider.configured()
            if not configured:
                state = "not_configured"
            elif self._breakers[name].state == "open":
                state = "paused"
            elif name in self._last_success:
                state = "connected"
            else:
                state = "failing" if name in self._last_error else "not_tested"
            main = model_for(name, AITask.EXPLAIN, self._chosen_model(name))
            who = BY_PROVIDER.get(name)
            providers.append(
                {
                    "id": name,
                    "title": provider.title,
                    "identity": who.name if who else None,
                    "reads_pictures": main.vision,
                    "searches_the_web": main.web,
                    "status": state,
                    "detail": None if configured and state != "failing" else (
                        self._last_error.get(name) if configured else provider.not_configured_reason()
                    ),
                    "model": main.id,
                    "price_per_million_tokens": {"input": main.input_price, "output": main.output_price},
                    "price_source": main.price_source or None,
                    "price_checked_on": main.price_checked_on or None,
                    "notes": main.notes or None,
                    "last_success_at": self._last_success[name].isoformat() if name in self._last_success else None,
                }
            )  # fmt: skip
        return {
            "mode": "model" if self.available else "rules",
            "primary": self._settings.ai_primary_provider,
            "providers": providers,
            "budget_usd": self._settings.ai_daily_budget_usd,
            "spent_today_usd": round(self.spent_today(), 6),
            "tasks": {
                task.value: [m.id for m in self.route(task).models] or [LOCAL] for task in AITask
            },
        }  # fmt: skip

    def usage(self, user_id: str | None, days: int = 30) -> dict[str, Any]:
        """Calls, failures, tokens, cost, and speed by day and by provider. Without a user, for the whole server."""
        first = (self._clock() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        query = select(AIUsageRecord).where(AIUsageRecord.day >= first).order_by(AIUsageRecord.created_at)
        if user_id is not None:
            query = query.where(AIUsageRecord.user_id == user_id)
        by_day: dict[str, float] = {}
        rows: dict[str, dict[str, Any]] = {}
        times: dict[str, list[float]] = {}
        with self._db.read_session() as db:
            for call in db.execute(query).scalars():
                by_day[call.day] = by_day.get(call.day, 0.0) + call.cost_usd
                row = rows.setdefault(
                    call.provider,
                    {"calls": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "failures": {}},
                )
                row["calls"] += 1
                row["input_tokens"] += call.input_tokens
                row["output_tokens"] += call.output_tokens
                row["cost_usd"] += call.cost_usd
                if call.status == "ok":
                    times.setdefault(call.provider, []).append(call.latency_ms)
                else:
                    row["failed"] += 1
                    row["failures"][call.status] = row["failures"].get(call.status, 0) + 1
        for name, row in rows.items():
            speeds = sorted(times.get(name, []))
            row["cost_usd"] = round(row["cost_usd"], 6)
            row["typical_ms"] = round(speeds[len(speeds) // 2], 1) if speeds else None
            row["slow_ms"] = round(speeds[min(len(speeds) - 1, int(len(speeds) * 0.95))], 1) if speeds else None
        return {
            "days": days, "since": first, "cost_usd": round(sum(by_day.values()), 6),
            "by_day": [{"day": d, "cost_usd": round(c, 6)} for d, c in sorted(by_day.items())],
            "by_provider": [{"id": name, **row} for name, row in sorted(rows.items())],
        }  # fmt: skip

    def close(self) -> None:
        for provider in self._providers.values():
            provider.close()
