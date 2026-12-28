"""Runs agents: permissions, time limits, errors turned into answers, and a record of every run."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace

from core.exceptions import (
    DataQualityError,
    InsufficientDataError,
    InvalidRequestError,
    JarvisError,
    MissingFxRateError,
    NotFoundError,
    PermissionDeniedError,
    ProviderUnavailableError,
    StaleMarketDataError,
)
from core.observability.metrics import METRICS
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
from services.agents.platform import PlatformData
from services.agents.registry import get_agent as get_spec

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
    def __init__(self, *, workers: int = 8) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="agent")

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def run(self, agent_id: str, request: AgentRequest, data: PlatformData) -> AgentResult:
        return self.run_many([agent_id], request, data)[0]

    def run_many(
        self,
        agent_ids: Sequence[str],
        request: AgentRequest,
        data: PlatformData,
        *,
        session_id: str | None = None,
        deadline_seconds: float = 120.0,
    ) -> list[AgentResult]:
        """Every agent gets its own answer; one that fails never stops the others. Order is kept."""
        specs = [get_spec(a) for a in dict.fromkeys(agent_ids)]
        deadline = time.monotonic() + deadline_seconds
        tasks = {s.id: _Task(s, threading.Event()) for s in specs}
        futures: dict[Future[AgentResult], str] = {
            self._pool.submit(self._one, tasks[s.id], request, data): s.id for s in specs
        }
        results: dict[str, AgentResult] = {}
        pending = set(futures)
        while pending:
            done, pending = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
            for future in done:
                results[futures[future]] = future.result()
            now = time.monotonic()
            for future in list(pending):
                task = tasks[futures[future]]
                late = task.started is not None and now - task.started > task.spec.timeout_seconds
                if late or now > deadline:
                    task.cancelled.set()
                    future.cancel()
                    pending.discard(future)
                    results[task.spec.id] = self._result(
                        task.spec, AgentStatus.TIMEOUT, "It did not finish in time.",
                        (now - (task.started or now)) * 1000,
                    )  # fmt: skip
        ordered = [replace(results[s.id], run_id=f"run_{uuid.uuid4().hex[:24]}") for s in specs]
        self._record(ordered, request, data, session_id)
        return ordered

    def _result(
        self, spec: AgentSpec, status: AgentStatus, summary: str, duration_ms: float, **fields: object
    ) -> AgentResult:
        METRICS.increment("agent_runs_total", agent=spec.id, status=status.value)
        METRICS.observe_ms("agent_duration_ms", duration_ms, division=spec.division)
        return AgentResult(
            spec.id, spec.title, spec.division, status, summary, duration_ms, spec.evidence.value,
            **fields,  # type: ignore[arg-type]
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
        except JarvisError as exc:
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
