"""Paper trials: a saved strategy is followed on prices that did not exist when the trial began.

A back-test can be tuned until it looks good. A trial cannot. Its settings and assumptions are fixed at the start, every
bar it is judged on came later, and the result is decided once, on the first bar at which both minimums are reached.
Waiting longer for a better number would only be choosing the lucky moment.

Only a strategy that passed its trial on an instrument may be named on a real-money order for that instrument. A trial
goes on after it was passed, and the strategy loses its place when its losses go beyond the limit.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from scipy import stats
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from core.contracts.market import CandleSeries, Timeframe
from core.exceptions import ApexError, ConflictError, InvalidRequestError, NotFoundError
from infrastructure.database.models import ExperimentRecord, StrategyTrialRecord, StrategyVersionRecord
from infrastructure.database.session import DatabaseManager
from services.market_data.service import MAX_BARS, MarketDataService
from services.monitoring.notifications import Severity, notify
from services.research.backtest import BacktestConfig, BacktestResult, performance, run_backtest
from services.research.strategies import StrategyTemplate, get_template

#: Both must be reached before a result is given.
MIN_DAYS = 90
MIN_TRADES = 20
#: The deepest fall allowed: this many times the back-test's own, but never less than the floor or more than the cap.
_FALL_FACTOR, _FALL_FLOOR, _FALL_CAP = 1.5, 5.0, 30.0
#: A trial nobody could follow for this long says nothing about today.
_STALE_AFTER = timedelta(days=7)
RUNNING, PASSED = "running", "passed"
#: Trials that are still followed.
ACTIVE = (RUNNING, PASSED)


@dataclass(frozen=True)
class Measured:
    """The trial up to one bar."""

    metrics: dict[str, Any]
    closed: int
    days: int
    multiples: tuple[float, ...]


class StrategyTrials:
    def __init__(self, db: DatabaseManager, market_data: MarketDataService, clock: Callable[[], datetime]) -> None:
        self._db, self._md, self._clock = db, market_data, clock

    # Starting and ending ------------------------------------------------------------------------------------

    def start(self, user_id: str, version_id: str, experiment_id: str) -> dict[str, Any]:
        """Begin a trial with the settings and assumptions of a back-test that supports it."""
        with self._db.read_session() as db:
            version = _version_of(db, user_id, version_id)
            proof = _proof(db, user_id, experiment_id, version)
            asked, outcome = proof.config_json, proof.result_json
        frame, symbol = Timeframe.parse(asked["timeframe"]), asked["instrument"]
        template, instrument = get_template(version.template_id), self._md.resolve(symbol)
        if self._bars_needed(template, frame, MIN_DAYS) > MAX_BARS:
            raise InvalidRequestError(
                f"A trial lasts at least {MIN_DAYS} days, and {frame.value} bars are too many for that. "
                "Test the strategy on longer bars first."
            )
        # A trial needs real prices. This refuses when there is no source for them.
        self._md.get_candles(instrument.symbol, frame, 300, allow_simulated=False)
        unseen = outcome["out_of_sample"]
        now = self._clock()
        with self._db.session() as db:
            version = _version_of(db, user_id, version_id)
            if version.stage == "retired":
                raise ConflictError("This strategy is retired. Save it again to start a trial.")
            running = db.execute(
                select(func.count()).select_from(StrategyTrialRecord).where(
                    StrategyTrialRecord.version_id == version.id, StrategyTrialRecord.instrument == instrument.symbol,
                    StrategyTrialRecord.timeframe == frame.value, StrategyTrialRecord.status.in_(ACTIVE),
                )
            ).scalar_one()  # fmt: skip
            if running:
                raise ConflictError("A trial of this strategy on this instrument is already running.")
            trial = StrategyTrialRecord(
                id=f"trl_{uuid.uuid4().hex[:16]}", user_id=user_id, version_id=version.id, experiment_id=proof.id,
                instrument=instrument.symbol, timeframe=frame.value, status=RUNNING,
                code_version=template.code_fingerprint, config_json=dict(asked["config"]),
                expected_json={
                    "return_pct": unseen["return_pct"], "sharpe_ratio": unseen["sharpe_ratio"],
                    "max_drawdown_pct": unseen["max_drawdown_pct"], "average_r": unseen.get("average_r"),
                    "evidence": outcome["verdict"]["evidence"],
                },
                counts_from_ts=int(now.timestamp()), result_json={}, started_at=now,
            )  # fmt: skip
            db.add(trial)
            if version.stage != "ready":
                version.stage = "paper"
            version.notes = f"{version.notes}\npaper: {proof.id}, {trial.id}".strip()[:4000]
            self._db.append_audit_event(
                db, "STRATEGY_TRIAL_STARTED", user_id,
                {"trial_id": trial.id, "strategy": version.name, "version": version.version, "instrument": symbol},
            )  # fmt: skip
            db.flush()
            return _view(trial, version, now)

    def stop(self, user_id: str, trial_id: str) -> dict[str, Any]:
        """End a trial before it is decided. It cannot go on later; a new one starts from zero."""
        now = self._clock()
        with self._db.session() as db:
            trial, version = _trial_of(db, user_id, trial_id, lock=True)
            if trial.status not in ACTIVE:
                raise ConflictError("This trial has already ended.")
            self._end(db, trial, version, "stopped", "You stopped it.", now)
            db.flush()
            return _view(trial, version, now)

    def stop_all(self, db: Session, version: StrategyVersionRecord, why: str) -> None:
        """End every trial of a strategy that the person retires."""
        rows = db.execute(
            select(StrategyTrialRecord).where(
                StrategyTrialRecord.version_id == version.id, StrategyTrialRecord.status.in_(ACTIVE)
            )
        ).scalars().all()  # fmt: skip
        for trial in rows:
            self._end(db, trial, version, "stopped", why, self._clock())

    # Following ----------------------------------------------------------------------------------------------

    def follow(self, user_id: str, trial_id: str) -> dict[str, Any]:
        """Add the bars that have closed since the last look, and decide the trial when it is due."""
        with self._db.read_session() as db:
            trial, version = _trial_of(db, user_id, trial_id)
        if trial.status not in ACTIVE:
            raise ConflictError("This trial has ended.")
        now = self._clock()
        template = get_template(version.template_id)
        frame, instrument = Timeframe.parse(trial.timeframe), self._md.resolve(trial.instrument)
        age = max(0, (now - trial.started_at).days)
        count = min(MAX_BARS, max(300, self._bars_needed(template, frame, age)))
        series = self._md.get_candles(instrument.symbol, frame, count, allow_simulated=False)
        first = int(np.searchsorted(series.epochs, trial.counts_from_ts))
        if first < template.warmup:
            raise InvalidRequestError("The source no longer has the prices from before the trial, which are needed.")
        result = None
        if first < len(series):
            result = run_backtest(
                series, instrument, template, version.params_json, BacktestConfig(**trial.config_json),
                first_bar=first, fewest_bars=1,
            )  # fmt: skip
        same_code = trial.code_version == template.code_fingerprint
        with self._db.session() as db:
            trial, version = _trial_of(db, user_id, trial_id, lock=True)
            if trial.status in ACTIVE:
                self._record(db, trial, version, series, result, same_code, now)
                db.flush()
            return _view(trial, version, now)

    def follow_all(self) -> str:
        """The background job. A trial whose source is unreachable is left as it was and tried again later."""
        with self._db.read_session() as db:
            query = select(StrategyTrialRecord.user_id, StrategyTrialRecord.id)
            waiting = db.execute(query.where(StrategyTrialRecord.status.in_(ACTIVE))).all()
        failed = 0
        for user_id, trial_id in waiting:
            try:
                self.follow(user_id, trial_id)
            except ApexError:
                failed += 1
        return f"{len(waiting) - failed} paper trials followed, {failed} could not be"

    def _record(
        self, db: Session, trial: StrategyTrialRecord, version: StrategyVersionRecord, series: CandleSeries,
        result: BacktestResult | None, same_code: bool, now: datetime,
    ) -> None:  # fmt: skip
        trial.checked_at = now
        if not same_code:
            self._end(
                db, trial, version, "failed",
                "The strategy's code changed with an update of the application, so the trial no longer tests what was "
                "saved. Back-test it again and start a new trial.", now,
            )  # fmt: skip
            return
        if result is None:
            return
        before = trial.result_json or {}
        closed = [t for t in result.trades if t.reason != "end_of_data"]
        trades = [t.as_dict() for t in closed]
        rewritten = _rewritten(before.get("trades", []), trades)
        changed = int(before.get("changed_trades", 0)) + rewritten
        started = trial.started_at
        so_far = _measure(result, result.last_bar - 1, started, now)
        due = _due(result, series, started)
        decided = before.get("decision")
        rows = self._requirements(trial, so_far, changed, final=False)
        if decided is None and due is not None:
            at = series.candles[due].timestamp
            rows = self._requirements(trial, _measure(result, due, started, at), changed, final=True)
            decided = {"at": at.isoformat(), "passed": all(r["passed"] for r in rows), "requirements": rows}
        open_now = next((t for t in result.trades if t.reason == "end_of_data"), None)
        trial.last_ts, trial.trades = int(series.epochs[-1]), len(closed)
        trial.bars = result.last_bar - result.first_bar
        trial.result_json = {
            "metrics": so_far.metrics, "curve": _curve(result, series), "trades": trades[-300:],
            "open": open_now.as_dict() if open_now is not None else None, "requirements": rows, "decision": decided,
            "changed_trades": changed, "days": so_far.days, "data": series.provenance(),
        }  # fmt: skip
        fell = next(r for r in rows if r["name"] == "fall_within_limit")
        name = f"{version.name} on {trial.instrument}"
        if fell["passed"] is False:
            word = "withdrawn" if trial.status == PASSED else "failed"
            self._end(db, trial, version, word, fell["detail"], now)
        elif trial.status == RUNNING and decided is not None:
            if decided["passed"]:
                trial.status, version.stage = PASSED, "ready"
                trial.note = "It met every requirement. It is still followed."
                self._db.append_audit_event(db, "STRATEGY_TRIAL_PASSED", trial.user_id, {"trial_id": trial.id})
                _tell(db, trial.user_id, "info", f"Paper trial passed: {name}", trial.note, now)
            else:
                missed = " ".join(r["detail"] for r in decided["requirements"] if not r["passed"])
                self._end(db, trial, version, "failed", missed, now)

    def _requirements(
        self, trial: StrategyTrialRecord, now: Measured, changed: int, *, final: bool
    ) -> list[dict[str, Any]]:
        expected, limit = trial.expected_json, fall_limit(trial.expected_json)
        fall, earned = now.metrics["max_drawdown_pct"], now.metrics["return_pct"]
        rows: list[dict[str, Any]] = []

        def add(name: str, passed: bool | None, detail: str) -> None:
            rows.append({"name": name, "passed": passed, "detail": detail})

        add("enough_days", True if now.days >= MIN_DAYS else None, f"{now.days} of {MIN_DAYS} days have passed.")
        add("enough_trades", True if now.closed >= MIN_TRADES else None,
            f"{now.closed} of {MIN_TRADES} trades are finished.")  # fmt: skip
        add("made_money", (earned > 0) if final else None, f"{earned:+.2f}% after every charge.")
        add(
            "fall_within_limit", False if fall > limit else (True if final else None),
            f"The deepest fall was {fall:.1f}%. The limit is {limit:.1f}%.",
        )  # fmt: skip
        fits, detail = _fits(now.multiples, expected.get("average_r"))
        add("fits_the_back_test", fits if final else None, detail)
        share = changed / now.closed if now.closed else 0.0
        add(
            "record_unchanged", (share <= 0.1) if final else None,
            "Every trade stayed as it was first recorded." if not changed
            else f"{changed} trades changed afterwards, because the source corrected its prices.",
        )  # fmt: skip
        return rows

    def _end(
        self, db: Session, trial: StrategyTrialRecord, version: StrategyVersionRecord, word: str, why: str,
        now: datetime,
    ) -> None:  # fmt: skip
        trial.status, trial.note, trial.ended_at = word, why, now
        others = db.execute(
            select(StrategyTrialRecord.status).where(
                StrategyTrialRecord.version_id == version.id, StrategyTrialRecord.id != trial.id,
                StrategyTrialRecord.status.in_(ACTIVE),
            )
        ).scalars().all()  # fmt: skip
        if version.stage in ("paper", "ready"):
            version.stage = "ready" if PASSED in others else "paper" if others else "tested"
        self._db.append_audit_event(
            db, "STRATEGY_TRIAL_ENDED", trial.user_id,
            {"trial_id": trial.id, "strategy": version.name, "status": word, "reason": why},
        )  # fmt: skip
        if word != "stopped":
            title = "Strategy is no longer ready" if word == "withdrawn" else "Paper trial failed"
            _tell(db, trial.user_id, "warning", f"{title}: {version.name} on {trial.instrument}", why, now)

    @staticmethod
    def _bars_needed(template: StrategyTemplate, frame: Timeframe, days: int) -> int:
        """Warm-up and every bar since the start, as if the market never closed."""
        return template.warmup + 60 + int((days + 5) * 86_400 / frame.seconds) + 1

    # Reading ------------------------------------------------------------------------------------------------

    def all(self, user_id: str) -> list[dict[str, Any]]:
        now = self._clock()
        with self._db.read_session() as db:
            rows = db.execute(
                select(StrategyTrialRecord, StrategyVersionRecord)
                .join(StrategyVersionRecord, StrategyVersionRecord.id == StrategyTrialRecord.version_id)
                .where(StrategyTrialRecord.user_id == user_id)
                .order_by(StrategyTrialRecord.started_at.desc(), StrategyTrialRecord.id)
                .limit(200)
            ).all()
            return [_view(trial, version, now, full=False) for trial, version in rows]

    def one(self, user_id: str, trial_id: str) -> dict[str, Any]:
        with self._db.read_session() as db:
            return _view(*_trial_of(db, user_id, trial_id), self._clock())

    def ready(self, db: Session, user_id: str, name: str, instrument: str) -> tuple[bool, str]:
        """Whether a real-money order for ``instrument`` may name this strategy, and why or why not.

        ``name`` is what stands on the order: a saved strategy's name or its id.
        """
        version = db.execute(
            select(StrategyVersionRecord)
            .where(
                StrategyVersionRecord.user_id == user_id,
                or_(StrategyVersionRecord.id == name, func.substr(StrategyVersionRecord.name, 1, 64) == name),
            )
            .order_by(StrategyVersionRecord.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        if version is None:
            return False, f"“{name}” is not one of your saved strategies, so nothing shows that it was tested."
        title = f"“{version.name}” (version {version.version})"
        trial = db.execute(
            select(StrategyTrialRecord)
            .where(StrategyTrialRecord.version_id == version.id, StrategyTrialRecord.instrument == instrument)
            .order_by((StrategyTrialRecord.status == PASSED).desc(), StrategyTrialRecord.started_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if trial is None:
            return False, f"{title} has had no paper trial on {instrument}. Start one in the strategy lab."
        if trial.status != PASSED:
            state = "is still running" if trial.status == RUNNING else f"ended without success. {trial.note}"
            return False, f"The paper trial of {title} on {instrument} {state}".strip().rstrip(".") + "."
        if trial.checked_at is None or self._clock() - trial.checked_at > _STALE_AFTER:
            return False, f"The paper trial of {title} has not been followed lately. Open it in the strategy lab."
        return True, f"{title} passed its paper trial on {instrument} and is still within its limits."


# Measuring ----------------------------------------------------------------------------------------------------


def fall_limit(expected: dict[str, Any]) -> float:
    return min(_FALL_CAP, max(_FALL_FLOOR, _FALL_FACTOR * float(expected.get("max_drawdown_pct") or 0.0)))


def _measure(result: BacktestResult, bar: int, started: datetime, at: datetime) -> Measured:
    """The trial as it stood after ``bar``."""
    finished = [t for t in result.trades if t.exit_bar <= bar and t.reason != "end_of_data"]
    equity = result.equity[: bar - result.first_bar + 2]
    metrics = performance(equity, [t.net for t in finished], result.periods_per_year)
    keep = ("return_pct", "sharpe_ratio", "max_drawdown_pct", "win_rate", "profit_factor", "total_trades")
    return Measured(
        {k: metrics[k] for k in keep}, len(finished), max(0, (at - started).days),
        tuple(t.r_multiple for t in finished),
    )  # fmt: skip


def _due(result: BacktestResult, series: CandleSeries, started: datetime) -> int | None:
    """The first bar at which there were enough days and enough finished trades."""
    finished = sorted(t.exit_bar for t in result.trades if t.reason != "end_of_data")
    if len(finished) < MIN_TRADES:
        return None
    late = started + timedelta(days=MIN_DAYS)
    for bar in range(finished[MIN_TRADES - 1], result.last_bar):
        if series.candles[bar].timestamp >= late:
            return bar
    return None


def _fits(multiples: tuple[float, ...], expected: float | None) -> tuple[bool, str]:
    """Whether the average trade is not clearly worse than in the back-test."""
    if expected is None or len(multiples) < 5:
        return True, "There are too few trades to compare with the back-test."
    mean = float(np.mean(multiples))
    chance = 1.0
    if float(np.std(multiples)) > 1e-12:
        chance = float(stats.ttest_1samp(multiples, expected, alternative="less").pvalue)
    elif mean < expected:
        chance = 0.0
    text = f"The average trade brought {mean:+.2f} times its risk, against {expected:+.2f} in the back-test."
    return chance >= 0.05, text if chance >= 0.05 else f"{text} That is clearly worse."


def _rewritten(before: list[dict[str, Any]], now: list[dict[str, Any]]) -> int:
    """Trades that were finished at the last look and are different or gone now."""
    current = {(t["entry_time"], t["exit_time"], t["side"]) for t in now}
    return sum((t["entry_time"], t["exit_time"], t["side"]) not in current for t in before)


def _curve(result: BacktestResult, series: CandleSeries, points: int = 300) -> list[dict[str, Any]]:
    equity = result.equity[1:]
    keep = sorted(set(np.linspace(0, len(equity) - 1, min(points, len(equity))).astype(int).tolist()))
    return [
        {"time": series.candles[result.first_bar + i].timestamp.isoformat(), "equity": round(float(equity[i]), 2)}
        for i in keep
    ]


# Records ------------------------------------------------------------------------------------------------------


def _version_of(db: Session, user_id: str, version_id: str) -> StrategyVersionRecord:
    row = db.get(StrategyVersionRecord, version_id)
    if row is None or row.user_id != user_id:
        raise NotFoundError("There is no saved strategy with that id.")
    return row


def _tell(db: Session, user_id: str, severity: Severity, title: str, text: str, now: datetime) -> None:
    notify(db, user_id, severity, "strategy_trial", title, text).created_at = now


def _trial_of(
    db: Session, user_id: str, trial_id: str, *, lock: bool = False
) -> tuple[StrategyTrialRecord, StrategyVersionRecord]:
    row = db.get(StrategyTrialRecord, trial_id, with_for_update=lock or None)
    if row is None or row.user_id != user_id:
        raise NotFoundError("There is no paper trial with that id.")
    return row, _version_of(db, user_id, row.version_id)


def _proof(db: Session, user_id: str, experiment_id: str, version: StrategyVersionRecord) -> ExperimentRecord:
    proof = db.get(ExperimentRecord, experiment_id)
    if proof is None or proof.user_id != user_id:
        raise NotFoundError("There is no experiment with that id.")
    supports(proof, version, trial=True)
    return proof


def supports(proof: ExperimentRecord, version: StrategyVersionRecord, *, trial: bool) -> None:
    """Refuse an experiment that says nothing about this strategy, or that speaks against a trial."""
    result = proof.result_json
    if proof.strategy != version.template_id or result.get("settings") != version.params_json:
        raise InvalidRequestError("That experiment used a different strategy or different settings.")
    if not proof.is_real_data:
        raise InvalidRequestError("That experiment ran on simulated prices.")
    if trial and result["verdict"]["evidence"] == "none":
        raise InvalidRequestError(f"The experiment does not support it. {result['verdict']['summary']}")


def _view(
    trial: StrategyTrialRecord, version: StrategyVersionRecord, now: datetime, *, full: bool = True
) -> dict[str, Any]:
    result = trial.result_json or {}
    out = {
        "id": trial.id, "status": trial.status, "strategy": version.name, "version": version.version,
        "version_id": version.id, "strategy_id": version.template_id, "stage": version.stage,
        "settings": version.params_json, "instrument": trial.instrument, "timeframe": trial.timeframe,
        "experiment_id": trial.experiment_id, "started_at": trial.started_at.isoformat(),
        "checked_at": trial.checked_at.isoformat() if trial.checked_at else None,
        "ended_at": trial.ended_at.isoformat() if trial.ended_at else None, "note": trial.note,
        "days": result.get("days", max(0, ((trial.ended_at or now) - trial.started_at).days)),
        "days_needed": MIN_DAYS, "trades": trial.trades, "trades_needed": MIN_TRADES, "bars": trial.bars,
        "fall_limit_pct": round(fall_limit(trial.expected_json), 1), "expected": trial.expected_json,
        "metrics": result.get("metrics"), "requirements": result.get("requirements", []),
        "decision": result.get("decision"),
    }  # fmt: skip
    if full:
        out.update({k: result.get(k) for k in ("curve", "trades", "open", "changed_trades", "data")})
        out["finished_trades"] = out.pop("trades") or []
        out["trades"] = trial.trades
        out["assumptions"] = trial.config_json
    return out
