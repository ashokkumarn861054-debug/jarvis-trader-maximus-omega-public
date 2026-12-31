"""Paper trials: judged only on later prices, decided once, and needed before a strategy counts as ready."""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import select

from core.contracts.market import Timeframe
from core.exceptions import ApexError, ConflictError, InvalidRequestError, NotFoundError
from infrastructure.database.models import (
    AuditLogRecord,
    ExperimentRecord,
    NotificationRecord,
    StrategyTrialRecord,
    StrategyVersionRecord,
)
from services.research.backtest import BacktestConfig
from services.research.lab import StrategyLab
from services.research.trials import MIN_DAYS, MIN_TRADES, StrategyTrials, fall_limit
from tests.support.database import add_user
from tests.support.trading import USER, make_desk

COIN = "BTCUSD"
SETTINGS = {"fast": 5, "slow": 20}
BEFORE = 600


def moves(days: int, *, seed: int = 5, trend: float = 0.5) -> np.ndarray:
    """Hourly moves that continue for a while. Without ``trend`` they are noise, on which charges are lost."""
    rng = np.random.default_rng(seed)
    out, drift = np.empty(days * 24), 0.0
    for i in range(len(out)):
        drift = 0.97 * drift + rng.normal(0, 0.0012)
        out[i] = trend * drift + rng.normal(0, 0.003)
    return out


class Room:
    """A desk with an hourly coin price that goes on as the clock moves."""

    def __init__(self, days: int = 220, *, trend: float = 0.5, seed: int = 5, config: BacktestConfig | None = None):
        self.desk = make_desk()
        self.closes = 50_000 * np.exp(
            np.cumsum(np.concatenate([moves(BEFORE // 24, seed=1), moves(days, seed=seed, trend=trend)]))
        )
        self.hours = 0
        self.trials = StrategyTrials(self.desk.db, self.desk.market, self.desk.clock)
        self.lab = StrategyLab(self.desk.db, self.desk.market, clock=self.desk.clock, trials=self.trials)
        self.config = config or BacktestConfig()
        self.show()

    def show(self) -> None:
        self.desk.provider.set_closes(COIN, Timeframe.H1, self.closes[: BEFORE + self.hours].tolist(), volume=1e6)
        self.desk.market.clear_cache()

    def later(self, *, days: float = 0, hours: int = 0) -> None:
        hours += round(days * 24)
        self.hours += hours
        self.desk.clock.advance(seconds=hours * 3600)
        self.show()

    def saved(self, name: str = "Trend", **settings) -> str:
        return self.lab.save_version(USER, name, "ema_crossover", {**SETTINGS, **settings})["id"]

    def proof(self, version_id: str, **changes) -> str:
        """A stored back-test that supports the strategy, written directly to keep these tests quick."""
        with self.desk.db.session() as db:
            version = db.get_one(StrategyVersionRecord, version_id)
            count = len(db.execute(select(ExperimentRecord.id)).all())
            fields = {
                "id": f"exp_{count}", "user_id": USER, "kind": "strategy", "strategy": version.template_id,
                "instrument": COIN, "timeframe": "H1", "data_fingerprint": "d", "config_fingerprint": "c",
                "code_version": "v", "seed": 7, "is_real_data": True,
                "config_json": {"instrument": COIN, "timeframe": "H1", "config": self.config.as_dict()},
                "result_json": {
                    "settings": version.params_json, "verdict": {"evidence": "weak", "summary": "It may be luck."},
                    "out_of_sample": {
                        "return_pct": 9.0, "sharpe_ratio": 1.1, "max_drawdown_pct": 12.0, "average_r": 0.1,
                    },
                },
            }  # fmt: skip
            db.add(ExperimentRecord(**{**fields, **changes}))
            return fields["id"]

    def begin(self, name: str = "Trend", **settings) -> str:
        version = self.saved(name, **settings)
        return self.trials.start(USER, version, self.proof(version))["id"]

    def follow(self, trial: str) -> dict:
        return self.trials.follow(USER, trial)

    def stage(self, trial: str) -> str:
        return self.trials.one(USER, trial)["stage"]

    def ready(self, name: str = "Trend", instrument: str = COIN) -> tuple[bool, str]:
        with self.desk.db.read_session() as db:
            return self.trials.ready(db, USER, name, instrument)

    def told(self) -> list[str]:
        with self.desk.db.read_session() as db:
            return [n.title for n in db.execute(select(NotificationRecord)).scalars()]


def by_name(view: dict) -> dict:
    return {r["name"]: r["passed"] for r in view["requirements"]}


def test_only_bars_that_open_after_the_start_count():
    room = Room()
    room.later(hours=0)
    room.desk.clock.advance(seconds=1200)
    trial = room.begin()
    first = room.follow(trial)
    assert (first["bars"], first["trades"], first["status"]) == (0, 0, "running") and first["checked_at"]
    room.later(hours=5)
    seen = room.follow(trial)
    started = room.trials.one(USER, trial)["started_at"]
    assert seen["bars"] == 4, "the bar that was open at the start does not count"
    assert all(point["time"] >= started for point in seen["curve"])
    assert by_name(seen) == dict.fromkeys(by_name(seen)), "nothing is decided yet"
    assert seen["data"]["is_real_market_data"] and "of 90 days" in seen["requirements"][0]["detail"]


def test_the_result_does_not_depend_on_when_somebody_looks():
    """The decision falls on the first bar with enough days and trades, so nobody can wait for a lucky moment."""
    often, once = Room(), Room()
    a, b = often.begin(), once.begin()
    often.later(hours=2)
    once.later(hours=2)
    views = []
    for _ in range(15):
        often.later(days=10)
        views.append(often.trials.one(USER, a) if views and views[-1]["ended_at"] else often.follow(a))
    once.later(days=150)
    late = once.follow(b)
    assert views[-1]["decision"] == late["decision"] and late["decision"] is not None
    waited = datetime.fromisoformat(late["decision"]["at"]) - datetime.fromisoformat(late["started_at"])
    assert timedelta(days=MIN_DAYS) <= waited < timedelta(days=MIN_DAYS + 10)
    assert [v["decision"] is not None for v in views].index(True) == next(
        i for i, _ in enumerate(views) if views[i]["days"] >= MIN_DAYS and views[i]["trades"] >= MIN_TRADES
    )


def test_a_passed_trial_makes_the_strategy_ready_for_that_instrument_only():
    room = Room()
    trial = room.begin()
    assert room.stage(trial) == "paper"
    passed, why = room.ready()
    assert not passed and "still running" in why
    room.later(days=100)
    view = room.follow(trial)
    assert view["status"] == "passed" and view["stage"] == "ready" and all(by_name(view).values()), view["requirements"]
    assert view["trades"] >= MIN_TRADES and view["metrics"]["return_pct"] > 0
    assert room.told() == ["Paper trial passed: Trend on BTCUSD"]
    assert room.ready() == (True, room.ready()[1]) and "within its limits" in room.ready()[1]
    assert room.ready(view["version_id"])[0] is True
    assert (
        room.ready(instrument="ETHUSD")[0] is False and "no paper trial on ETHUSD" in room.ready(instrument="ETHUSD")[1]
    )
    assert room.ready("Something else")[0] is False
    # A new version of the same name has to earn it again.
    room.saved("Trend", fast=8)
    assert room.ready()[0] is False
    with room.desk.db.read_session() as db:
        kinds = [r.event_type for r in db.execute(select(AuditLogRecord)).scalars()]
    assert "STRATEGY_TRIAL_STARTED" in kinds and "STRATEGY_TRIAL_PASSED" in kinds


def test_a_ready_strategy_that_nobody_follows_is_not_ready():
    room = Room()
    trial = room.begin()
    room.later(days=100)
    room.follow(trial)
    room.later(days=8)
    assert room.ready()[0] is False and "not been followed lately" in room.ready()[1]
    room.follow(trial)
    assert room.ready()[0] is True


def test_a_losing_trial_fails_and_the_strategy_goes_back():
    room = Room(trend=0.0)
    trial = room.begin()
    room.later(days=130)
    view = room.follow(trial)
    assert view["status"] == "failed" and view["stage"] == "tested" and view["ended_at"]
    assert room.told() == ["Paper trial failed: Trend on BTCUSD"]
    assert room.ready()[0] is False and "without success" in room.ready()[1]
    with pytest.raises(ConflictError):
        room.follow(trial)


def test_a_fall_beyond_the_limit_ends_the_trial_at_once():
    room = Room(trend=0.0, config=BacktestConfig(spread=600.0, risk_per_trade=0.05))
    trial = room.begin()
    for _ in range(60):
        room.later(days=1)
        view = room.follow(trial)
        if view["ended_at"]:
            break
    assert view["status"] == "failed" and view["days"] < MIN_DAYS and view["decision"] is None
    assert "limit is 18.0%" in view["note"]


def test_a_ready_strategy_loses_its_place_when_it_falls_too_far():
    room = Room()
    trial = room.begin()
    room.later(days=100)
    assert room.follow(trial)["stage"] == "ready"
    with room.desk.db.session() as db:
        row = db.get_one(StrategyTrialRecord, trial)
        row.config_json = {**row.config_json, "spread": 900.0, "risk_per_trade": 0.05}
    room.later(days=1)
    view = room.follow(trial)
    assert (view["status"], view["stage"]) == ("withdrawn", "tested") and room.ready()[0] is False
    assert room.told()[-1] == "Strategy is no longer ready: Trend on BTCUSD"
    assert view["decision"]["passed"] is True, "the record of what was decided stays"


def test_corrected_prices_are_noticed():
    room = Room()
    trial = room.begin()
    room.later(days=40)
    before = room.follow(trial)
    assert before["trades"] > 3 and before["changed_trades"] == 0
    room.closes[BEFORE + 100 : BEFORE + 160] *= np.linspace(1.0, 1.2, 60)
    room.closes[BEFORE + 160 :] *= 1.2
    room.later(days=1)
    after = room.follow(trial)
    assert after["changed_trades"] >= 1
    assert "corrected its prices" in next(r for r in after["requirements"] if r["name"] == "record_unchanged")["detail"]


def test_a_change_in_the_strategys_code_ends_the_trial():
    room = Room()
    trial = room.begin()
    with room.desk.db.session() as db:
        db.get_one(StrategyTrialRecord, trial).code_version = "an older version"
    room.later(days=2)
    view = room.follow(trial)
    assert view["status"] == "failed" and "code changed" in view["note"]


def test_only_supporting_evidence_starts_a_trial():
    room = Room()
    version = room.saved()
    with pytest.raises(NotFoundError):
        room.trials.start(USER, version, "exp_none")
    lost = {
        "settings": room.lab.versions(USER)[0]["settings"], "verdict": {"evidence": "none", "summary": "It lost."},
    }  # fmt: skip
    for changes, says in (
        ({"strategy": "breakout_atr"}, "different strategy"),
        ({"is_real_data": False}, "simulated"),
        ({"result_json": lost}, "does not support"),
        ({"config_json": {"instrument": COIN, "timeframe": "M1", "config": {}}}, "too many"),
    ):
        with pytest.raises(InvalidRequestError, match=says):
            room.trials.start(USER, version, room.proof(version, **changes))
    with pytest.raises(InvalidRequestError, match="Only a passed paper trial"):
        room.lab.set_stage(USER, version, "ready")
    assert room.trials.all(USER) == []


def test_one_trial_at_a_time_and_only_for_its_owner():
    room = Room()
    trial = room.begin()
    view = room.trials.one(USER, trial)
    with pytest.raises(ConflictError, match="already running"):
        room.trials.start(USER, view["version_id"], view["experiment_id"])
    add_user(room.desk.db, "user_2")
    assert room.trials.all("user_2") == []
    for call in (room.trials.one, room.trials.follow, room.trials.stop):
        with pytest.raises(NotFoundError):
            call("user_2", trial)
    with pytest.raises(NotFoundError):
        room.trials.start("user_2", view["version_id"], view["experiment_id"])
    stopped = room.trials.stop(USER, trial)
    assert (stopped["status"], stopped["stage"]) == ("stopped", "tested") and room.told() == []
    with pytest.raises(ConflictError):
        room.trials.stop(USER, trial)
    again = room.trials.start(USER, view["version_id"], view["experiment_id"])
    assert again["stage"] == "paper" and len(room.trials.all(USER)) == 2


def test_retiring_a_strategy_ends_its_trial():
    room = Room()
    trial = room.begin()
    version = room.trials.one(USER, trial)["version_id"]
    assert room.lab.set_stage(USER, version, "retired")["stage"] == "retired"
    assert room.trials.one(USER, trial)["status"] == "stopped"
    with pytest.raises(ConflictError, match="retired"):
        room.trials.start(USER, version, "exp_0")


def test_the_background_job_goes_on_when_a_source_fails():
    room = Room()
    one, two = room.begin("One"), room.begin("Two", fast=6)
    room.later(days=3)
    assert room.trials.follow_all() == "2 paper trials followed, 0 could not be"
    room.later(days=1)
    room.desk.provider.failure = ApexError("The source is away.")
    before = [room.trials.one(USER, t)["bars"] for t in (one, two)]
    assert room.trials.follow_all() == "0 paper trials followed, 2 could not be"
    assert [room.trials.one(USER, t)["bars"] for t in (one, two)] == before
    assert room.trials.one(USER, one)["status"] == "running"


@pytest.mark.parametrize(("expected", "limit"), [(0.0, 5.0), (12.0, 18.0), (40.0, 30.0), (None, 5.0)])
def test_the_allowed_fall_follows_the_back_test_within_bounds(expected, limit):
    assert fall_limit({"max_drawdown_pct": expected}) == pytest.approx(limit)
