"""Runs agents: permissions, time limits, errors turned into answers, and a record of every run."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Sequence
from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass, replace
from functools import partial

from core.exceptions import (
    ApexError,
    DataQualityError,
    InsufficientDataError,
    InvalidRequestError,
    MissingFxRateError,
    NotFoundError,
    PermissionDeniedError,
    ProviderUnavailableError,
    StaleMarketDataError,
)
from core.observability import METRICS, TRACE
from infrastructure.database.models import AgentRunRecord
from services.agents.framework import (
    AgentCancelled,
    AgentContext,
    AgentRequest,
    AgentResult,
    AgentSpec,
    AgentStatus,
    NeedsInput,
    NotApplicable,
    Permission,
    clean,
    parse_params,
)
from services.agents.manifest import PAUSE_AFTER, PAUSE_SECONDS
from services.agents.platform import PlatformData
from services.agents.pool import Priority, PriorityPool
from services.agents.registry import get_agent as get_spec
from services.market_data.providers.base import CircuitBreaker
from services.monitoring.machine import usable_cores

log = logging.getLogger(__name__)

#: The permission of the person that each permission of an agent needs.
REQUIRED_SCOPE = {
    Permission.READ_MARKET: "read",
    Permission.READ_ACCOUNT: "read",
    Permission.READ_RESEARCH: "read",
    Permission.READ_SYSTEM: "read",
    Permission.PREVIEW_ORDER: "demo",
}
_NO_DATA = (
    InsufficientDataError,
    ProviderUnavailableError,
    StaleMarketDataError,
    MissingFxRateError,
    DataQualityError,
)


@dataclass
class _Task:
    spec: AgentSpec
    cancelled: threading.Event
    started: float | None = None


class AgentRunner:
    """Quick and heavy agents wait in separate queues, so that a long back-test never holds up a price reading."""

    def __init__(self, *, workers: int = 8, heavy_workers: int | None = None) -> None:
        heavy = heavy_workers or max(2, min(4, usable_cores() - 1))
        self._quick, self._heavy = PriorityPool(workers, "agent"), PriorityPool(heavy, "agent-heavy")
        #: Only agents that failed lately are in here, for the person whose request failed.
        self._breakers: dict[tuple[str, str], CircuitBreaker] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._quick.close()
        self._heavy.close()

    def run(self, agent_id: str, request: AgentRequest, data: PlatformData) -> AgentResult:
        return self.run_many([agent_id], request, data)[0]

    def load(self) -> dict[str, dict[str, int]]:
        pools = {"quick": self._quick, "heavy": self._heavy}
        return {name: {"workers": p.workers, "waiting": p.waiting} for name, p in pools.items()}

    def resting(self, user_id: str) -> set[str]:
        """Agents that failed several times in a row for this person and are not tried for now."""
        with self._lock:
            return {agent for (user, agent), b in self._breakers.items() if user == user_id and b.state == "open"}

    def _may_run(self, user_id: str, agent_id: str) -> bool:
        with self._lock:
            breaker = self._breakers.get((user_id, agent_id))
        return breaker is None or breaker.allow()

    def _remember(self, user_id: str, agent_id: str, *, broke: bool) -> None:
        with self._lock:
            if not broke:
                self._breakers.pop((user_id, agent_id), None)
                return
            key = (user_id, agent_id)
            breaker = self._breakers.setdefault(key, CircuitBreaker(PAUSE_AFTER, PAUSE_SECONDS))
        breaker.record_failure()

    def run_many(
        self,
        agent_ids: Sequence[str],
        request: AgentRequest,
        data: PlatformData,
        *,
        session_id: str | None = None,
        deadline_seconds: float = 120.0,
        priority: Priority = Priority.NOW,
        cancel: threading.Event | None = None,
    ) -> list[AgentResult]:
        """Every agent gets its own answer; one that fails never stops the others. Order is kept."""
        specs = [get_spec(a) for a in dict.fromkeys(agent_ids)]
        user = data.caller.user_id
        deadline = time.monotonic() + deadline_seconds
        tasks = {s.id: _Task(s, threading.Event()) for s in specs}
        futures: dict[Future[AgentResult], str] = {}
        results: dict[str, AgentResult] = {}
        broke: set[str] = set()
        for spec in specs:
            if self._may_run(user, spec.id):
                pool = self._heavy if spec.heavy else self._quick
                futures[pool.submit(priority, partial(self._one, tasks[spec.id], request, data))] = spec.id
            else:
                results[spec.id] = self._result(
                    spec, AgentStatus.PAUSED,
                    f"It failed {PAUSE_AFTER} times in a row, so it rests for a few minutes and is then tried again.",
                    0.0,
                )  # fmt: skip
        pending = set(futures)
        while pending:
            done, pending = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
            for future in done:
                results[futures[future]] = future.result()
            now = time.monotonic()
            stopped = cancel is not None and cancel.is_set()
            for future in list(pending):
                task = tasks[futures[future]]
                late = task.started is not None and now - task.started > task.spec.timeout_seconds
                if not (late or stopped or now > deadline):
                    continue
                task.cancelled.set()
                future.cancel()
                pending.discard(future)
                status, why = (
                    (AgentStatus.STOPPED, "You stopped it.") if stopped and not late
                    else (AgentStatus.TIMEOUT, "It did not finish in time.")
                )  # fmt: skip
                results[task.spec.id] = self._result(task.spec, status, why, (now - (task.started or now)) * 1000)
                if late:
                    broke.add(task.spec.id)
        broke |= {a for a in futures.values() if results[a].status is AgentStatus.FAILED}
        for agent_id in futures.values():
            # Waiting too long in the queue, or being stopped, says nothing against the agent.
            self._remember(user, agent_id, broke=agent_id in broke)
        ordered = [replace(results[s.id], run_id=f"run_{uuid.uuid4().hex[:24]}") for s in specs]
        self._record(ordered, request, data, session_id)
        return ordered

    def _result(
        self, spec: AgentSpec, status: AgentStatus, summary: str, duration_ms: float, **fields: object
    ) -> AgentResult:
        METRICS.increment("agent_runs_total", agent=spec.id, status=status.value)
        METRICS.observe_ms("agent_duration_ms", duration_ms, division=spec.division)
        broke = status in (AgentStatus.FAILED, AgentStatus.TIMEOUT)
        TRACE.add(
            "agent", spec.id, status.value, is_problem=broke, duration_ms=duration_ms, detail=summary if broke else None
        )
        return AgentResult(
            spec.id, spec.title, spec.division, status, summary, duration_ms, spec.evidence.value,
            version=spec.exact_version, **fields,  # type: ignore[arg-type]
        )  # fmt: skip

    def _one(self, task: _Task, request: AgentRequest, data: PlatformData) -> AgentResult:
        spec = task.spec
        task.started = start = time.monotonic()

        def elapsed() -> float:
            return (time.monotonic() - start) * 1000

        missing = sorted({REQUIRED_SCOPE[p] for p in spec.permissions} - set(data.caller.scopes))
        if missing:
            return self._result(spec, AgentStatus.DENIED, f"Your permissions do not include '{missing[0]}'.", elapsed())
        context = AgentContext(spec, request, data, data.platform.clock(), task.cancelled)
        try:
            params = parse_params(spec, request.params.get(spec.id, {}))
            context.check()
            output = spec.run(context, params)
            values = clean(output.data)
            if set(values) != set(spec.outputs):
                raise RuntimeError("The agent did not return what it describes.")
            stance = output.stance
            if stance is not None:
                stance = max(-1.0, min(1.0, float(stance)))
        except NeedsInput as exc:
            return self._result(spec, AgentStatus.NEEDS_INPUT, exc.message, elapsed())
        except NotApplicable as exc:
            return self._result(spec, AgentStatus.NOT_APPLICABLE, exc.message, elapsed())
        except _NO_DATA as exc:
            return self._result(
                spec, AgentStatus.NO_DATA, exc.message, elapsed(), sources=clean(context.sources),
            )  # fmt: skip
        except PermissionDeniedError as exc:
            return self._result(spec, AgentStatus.DENIED, exc.message, elapsed())
        except (InvalidRequestError, NotFoundError) as exc:
            return self._result(spec, AgentStatus.NEEDS_INPUT, exc.message, elapsed())
        except AgentCancelled:
            return self._result(spec, AgentStatus.TIMEOUT, "It was stopped before it finished.", elapsed())
        except ApexError as exc:
            log.warning("agent_failed", extra={"agent": spec.id, "code": exc.code})
            return self._result(spec, AgentStatus.FAILED, exc.message, elapsed())
        except Exception as exc:  # one broken agent must not break the answer
            log.exception("agent_crashed", extra={"agent": spec.id, "error": type(exc).__name__})
            return self._result(
                spec, AgentStatus.FAILED, f"It stopped with an internal error ({type(exc).__name__}).", elapsed()
            )
        real = [s["is_real"] for s in context.sources if "is_real" in s]
        return self._result(
            spec, AgentStatus.OK, output.summary, elapsed(), data=values, stance=stance,
            confidence=None if output.confidence is None else max(0.0, min(1.0, float(output.confidence))),
            warnings=list(dict.fromkeys([*output.warnings, *context.warnings])), sources=clean(context.sources),
            is_real_data=all(real) if real else None,
        )  # fmt: skip

    def _record(
        self, results: list[AgentResult], request: AgentRequest, data: PlatformData, session_id: str | None
    ) -> None:
        platform = data.platform
        now = platform.clock()
        try:
            with platform.db.session() as db:
                for r in results:
                    db.add(
                        AgentRunRecord(
                            id=r.run_id,
                            user_id=data.caller.user_id,
                            session_id=session_id,
                            agent_id=r.agent_id,
                            instrument=request.instrument,
                            status=r.status.value,
                            duration_ms=round(r.duration_ms, 2),
                            result_json=r.as_dict(),
                            created_at=now,
                        )  # fmt: skip
                    )
        except Exception as exc:  # the answer matters more than the record of it
            log.error("agent_runs_not_recorded", extra={"error": type(exc).__name__})
        self._keep_forecasts(results, request, data)

    def _keep_forecasts(self, results: list[AgentResult], request: AgentRequest, data: PlatformData) -> None:
        """Forecasts made from real prices are stored, so that they can be scored later."""
        for r in results:
            if r.status is not AgentStatus.OK or r.agent_id != "time_series" or request.instrument is None:
                continue
            forecast = r.data.get("forecast")
            if not isinstance(forecast, dict) or request.simulated:
                continue
            try:
                series = data.bars(r.sources[0]["symbol"], request.timeframe, request.bars)
                data.platform.forecasts.record(data.caller.user_id, series, forecast)
            except Exception as exc:  # storing a forecast is a side note to the answer
                log.warning("forecast_not_stored", extra={"error": type(exc).__name__})
