"""Alerts that keep watching prices and indicators, also after a restart.

A price alert looks at every bar since its last check as well as the current price, so a short spike between two
checks still fires it. Indicator alerts use closed bars only, because the bar in progress can still change its mind.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.contracts.market import CandleSeries, Timeframe
from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass
from core.exceptions import InvalidRequestError, JarvisError, NotFoundError
from core.money import plain
from core.observability import METRICS, get_logger
from infrastructure.database.models import MonitorRuleRecord, NotificationRecord
from infrastructure.database.session import DatabaseManager
from services.execution.paper.pricing import BarWalk, PriceDesk
from services.market_data.quality import bar_close_time
from services.market_data.service import MarketDataService
from services.markets.instruments import Instrument
from services.monitoring.notifications import notify
from services.quantitative.arrays import crosses_above, crosses_below
from services.quantitative.indicators import rsi, sma
from services.quantitative.volume import relative_volume

_LOG = get_logger(__name__)
MAX_ACTIVE_RULES = 200
#: Looking back a little further than the last check costs nothing and covers the bar that was in progress.
_OVERLAP = timedelta(minutes=2)
_FAILURE_NOTICE_AFTER = timedelta(hours=1)


@dataclass(frozen=True)
class Condition:
    id: str
    title: str
    #: What ``target_price`` means for this condition.
    target: str
    minimum: float
    maximum: float
    uses_bars: bool = False
    direction: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "target": self.target,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "uses_timeframe": self.uses_bars,
        }


_PRICE = ("price", 1e-9, 1e9)
CONDITIONS: dict[str, Condition] = {
    c.id: c
    for c in (
        Condition("price_above", "Price at or above", *_PRICE, direction=1),
        Condition("price_below", "Price at or below", *_PRICE, direction=-1),
        # These three work for long and short trades: the side of the current price decides which way they fire.
        Condition("stop_loss_hit", "Stop-loss reached", *_PRICE),
        Condition("take_profit_hit", "Take-profit reached", *_PRICE),
        Condition("invalidation", "Idea no longer valid", *_PRICE),
        Condition("rise_percent", "Up from the last close by", "percent", 0.01, 1000.0),
        Condition("fall_percent", "Down from the last close by", "percent", 0.01, 100.0),
        Condition("rsi_above", "RSI at or above", "RSI level", 1.0, 99.0, uses_bars=True),
        Condition("rsi_below", "RSI at or below", "RSI level", 1.0, 99.0, uses_bars=True),
        Condition("average_cross_up", "Close crosses above its average of", "bars", 2.0, 400.0, uses_bars=True),
        Condition("average_cross_down", "Close crosses below its average of", "bars", 2.0, 400.0, uses_bars=True),
        Condition("volume_spike", "Volume compared with its 20-bar average", "multiple", 1.1, 100.0, uses_bars=True),
        Condition("new_high", "Close above the highest of the last", "bars", 2.0, 400.0, uses_bars=True),
        Condition("new_low", "Close below the lowest of the last", "bars", 2.0, 400.0, uses_bars=True),
    )
}
_NATURAL_SIDE = {"take_profit_hit": 1, "stop_loss_hit": -1, "invalidation": -1}


@dataclass(frozen=True)
class _Outcome:
    """What a check found. ``error`` means the rule could not be judged."""

    hit: bool = False
    message: str = ""
    value: float | None = None
    error: str | None = None
    simulated: bool = False


@dataclass
class _Round:
    """Prices already fetched in this round, so that many rules on one symbol cost one request."""

    quotes: dict[str, MarketQuote | str] = field(default_factory=dict)
    bars: dict[tuple[str, str, int], CandleSeries | str] = field(default_factory=dict)


class MonitoringService:
    def __init__(
        self,
        db_manager: DatabaseManager,
        market_data: MarketDataService,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db_manager
        self._md = market_data
        self._clock = clock or (lambda: datetime.now(UTC))
        self._prices = PriceDesk(market_data, self._clock)

    # Managing rules -------------------------------------------------------------------------------------

    def create_rule(
        self, user_id: str, instrument: str, condition_type: str, target: float, timeframe: str | Timeframe = "H1"
    ) -> MonitorRuleRecord:
        condition = CONDITIONS.get(condition_type)
        if condition is None:
            raise InvalidRequestError(f"Unknown condition '{condition_type}'. Choose from {', '.join(CONDITIONS)}.")
        if not condition.minimum <= target <= condition.maximum:
            raise InvalidRequestError(
                f"The target for '{condition.title}' must be between {plain(condition.minimum)} and "
                f"{plain(condition.maximum)}."
            )
        symbol = self._md.resolve(instrument).symbol
        tf = Timeframe.parse(timeframe)
        direction = condition.direction
        if condition_type in _NATURAL_SIDE:
            direction = self._side_of(symbol, target, _NATURAL_SIDE[condition_type])
        now = self._clock()
        rule = MonitorRuleRecord(
            id=f"mon_{uuid.uuid4().hex[:14]}",
            user_id=user_id,
            instrument=symbol,
            condition_type=condition_type,
            target_price=target,
            timeframe=tf.value,
            direction=direction,
            is_active=True,
            triggered=False,
            created_at=now,
        )
        with self._db.session() as db:
            active = db.execute(
                select(func.count())
                .select_from(MonitorRuleRecord)
                .where(MonitorRuleRecord.user_id == user_id, MonitorRuleRecord.is_active.is_(True))
            ).scalar_one()
            if active >= MAX_ACTIVE_RULES:
                raise InvalidRequestError(f"You already have {MAX_ACTIVE_RULES} active alerts. Delete some first.")
            db.add(rule)
            db.flush()
            self._db.append_audit_event(
                db,
                "MONITOR_CREATED",
                user_id,
                {"rule_id": rule.id, "instrument": symbol, "condition": condition_type, "target": target},
            )
        return rule

    def _side_of(self, symbol: str, target: float, fallback: int) -> int:
        try:
            price = self._md.get_quote(symbol).mid
        except JarvisError:
            return fallback
        return 1 if target > price else -1

    def list_rules(self, user_id: str) -> list[MonitorRuleRecord]:
        with self._db.read_session() as db:
            return list(
                db.execute(
                    select(MonitorRuleRecord)
                    .where(MonitorRuleRecord.user_id == user_id)
                    .order_by(MonitorRuleRecord.created_at.desc(), MonitorRuleRecord.id)
                    .limit(500)
                ).scalars()
            )

    def delete_rule(self, user_id: str, rule_id: str) -> None:
        with self._db.session() as db:
            rule = db.get(MonitorRuleRecord, rule_id)
            if rule is None or rule.user_id != user_id:
                raise NotFoundError("Alert not found.")
            db.delete(rule)
            self._db.append_audit_event(db, "MONITOR_DELETED", user_id, {"rule_id": rule_id})

    # Checking rules -------------------------------------------------------------------------------------

    def evaluate(self, user_id: str | None = None, *, limit: int = 1_000) -> list[NotificationRecord]:
        """Check one user's alerts, or everyone's when called by the background worker.

        Prices are fetched before the transaction starts, so a slow source never holds a database lock.
        """
        query = select(MonitorRuleRecord).where(
            MonitorRuleRecord.is_active.is_(True), MonitorRuleRecord.triggered.is_(False)
        )
        if user_id is not None:
            query = query.where(MonitorRuleRecord.user_id == user_id)
        with self._db.read_session() as db:
            oldest_first = (MonitorRuleRecord.last_checked_at.asc().nulls_first(), MonitorRuleRecord.id)
            rules = list(db.execute(query.order_by(*oldest_first).limit(limit)).scalars())
        if not rules:
            return []
        now, prices = self._clock(), _Round()
        outcomes = {rule.id: self._check(rule, now, prices) for rule in rules}
        out: list[NotificationRecord] = []
        with self._db.session() as db:
            # Another process may have fired or deleted some of these in the meantime.
            still_waiting = db.execute(
                select(MonitorRuleRecord)
                .where(MonitorRuleRecord.id.in_(list(outcomes)), MonitorRuleRecord.is_active.is_(True))
                .with_for_update()
            ).scalars()
            for rule in still_waiting:
                record = self._record(db, rule, outcomes[rule.id], now)
                if record is not None:
                    out.append(record)
        METRICS.increment("monitor_checks_total", len(rules))
        return out

    def _record(
        self, db: Session, rule: MonitorRuleRecord, outcome: _Outcome, now: datetime
    ) -> NotificationRecord | None:
        if outcome.error is not None:
            # ``last_checked_at`` stays where it was, so the next good check also covers the time missed.
            rule.last_error, rule.failing_since = outcome.error[:255], rule.failing_since or now
            _LOG.info("alert could not be checked", extra={"rule_id": rule.id, "reason": outcome.error})
            if now - rule.failing_since < _FAILURE_NOTICE_AFTER or self._already_told(db, rule):
                return None
            return notify(
                db,
                rule.user_id,
                "warning",
                _failure_category(rule),
                f"An alert on {rule.instrument} is not working",
                f"It has had no usable price since {rule.failing_since:%d %b %H:%M} UTC. {outcome.error}",
            )
        rule.last_checked_at, rule.last_error, rule.failing_since = now, None, None
        if not outcome.hit:
            return None
        rule.triggered, rule.is_active, rule.triggered_at = True, False, now
        note = " This used simulated prices." if outcome.simulated else ""
        self._db.append_audit_event(
            db,
            "MONITOR_TRIGGERED",
            rule.user_id,
            {
                "rule_id": rule.id,
                "instrument": rule.instrument,
                "condition": rule.condition_type,
                "target": rule.target_price,
                "value": outcome.value,
                "simulated": outcome.simulated,
            },
        )
        return notify(
            db, rule.user_id, "alert", "monitor", f"{rule.instrument}: {self._title(rule)}", outcome.message + note
        )

    @staticmethod
    def _already_told(db: Session, rule: MonitorRuleRecord) -> bool:
        """One warning per run of failures."""
        found = db.execute(
            select(NotificationRecord.id)
            .where(
                NotificationRecord.user_id == rule.user_id,
                NotificationRecord.category == _failure_category(rule),
                NotificationRecord.created_at >= rule.failing_since,
            )
            .limit(1)
        ).first()
        return found is not None

    @staticmethod
    def _title(rule: MonitorRuleRecord) -> str:
        condition = CONDITIONS.get(rule.condition_type)
        return f"{condition.title if condition else rule.condition_type} {plain(rule.target_price)}"

    # Judging one rule -----------------------------------------------------------------------------------

    def _check(self, rule: MonitorRuleRecord, now: datetime, prices: _Round) -> _Outcome:
        condition = CONDITIONS.get(rule.condition_type)
        if condition is None:
            return _Outcome(error=f"The condition '{rule.condition_type}' is no longer supported.")
        try:
            instrument = self._md.resolve(rule.instrument)
            if condition.uses_bars:
                return self._check_bars(rule, prices)
            if condition.target == "percent":
                return self._check_change(rule, instrument, prices)
            return self._check_price(rule, instrument, now, prices)
        except JarvisError as exc:
            return _Outcome(error=exc.message)

    def _quote(self, symbol: str, prices: _Round) -> MarketQuote | str:
        if symbol not in prices.quotes:
            try:
                quote = self._md.get_quote(symbol)
                problem = f"The price is out of date: {quote.stale_reason}." if quote.is_stale else None
                prices.quotes[symbol] = problem or quote
            except JarvisError as exc:
                prices.quotes[symbol] = exc.message
        return prices.quotes[symbol]

    def _bars(self, symbol: str, timeframe: str, count: int, prices: _Round) -> CandleSeries | str:
        key = (symbol, timeframe, count)
        if key not in prices.bars:
            try:
                prices.bars[key] = self._md.get_candles(symbol, timeframe, count)
            except JarvisError as exc:
                prices.bars[key] = exc.message
        return prices.bars[key]

    def _check_price(self, rule: MonitorRuleRecord, instrument: Instrument, now: datetime, prices: _Round) -> _Outcome:
        quote = self._quote(rule.instrument, prices)
        if isinstance(quote, str):
            return _Outcome(error=quote)
        simulated = quote.data_class is DataClass.SIMULATED
        # Rows from before release 4.4 have no direction stored.
        side = rule.direction or CONDITIONS[rule.condition_type].direction or _NATURAL_SIDE[rule.condition_type]
        extreme, when = quote.mid, quote.timestamp
        since = max(rule.created_at, (rule.last_checked_at or rule.created_at) - _OVERLAP)
        walk = self._prices.bars_since(instrument, since, simulated=simulated) if now > since else BarWalk()
        for bar in walk.bars:
            reached = bar.candle.high if side == 1 else bar.candle.low
            if (reached - extreme) * side > 0:
                extreme, when = reached, bar.start
        if (extreme - rule.target_price) * side < 0:
            return _Outcome(simulated=simulated)
        digits = instrument.precision
        word = "rose to" if side == 1 else "fell to"
        return _Outcome(
            True,
            f"{instrument.symbol} {word} {extreme:,.{digits}f}, reaching your level of {rule.target_price:,.{digits}f} "
            f"at {when:%d %b %H:%M} UTC. The price is now {quote.mid:,.{digits}f}.",
            extreme,
            simulated=simulated,
        )

    def _check_change(self, rule: MonitorRuleRecord, instrument: Instrument, prices: _Round) -> _Outcome:
        quote = self._quote(rule.instrument, prices)
        if isinstance(quote, str):
            return _Outcome(error=quote)
        simulated = quote.data_class is DataClass.SIMULATED
        close = self._prices.close_before(instrument, _session_open(instrument, quote.timestamp), simulated=simulated)
        if close is None:
            return _Outcome(error="The previous close is not available.")
        change = (quote.mid / close - 1.0) * 100.0
        signed = change if rule.condition_type == "rise_percent" else -change
        if signed < rule.target_price:
            return _Outcome(simulated=simulated)
        digits = instrument.precision
        return _Outcome(
            True,
            f"{instrument.symbol} is {change:+.2f}% from its last close of {close:,.{digits}f}, "
            f"at {quote.mid:,.{digits}f}.",
            change,
            simulated=simulated,
        )

    def _check_bars(self, rule: MonitorRuleRecord, prices: _Round) -> _Outcome:
        kind, target = rule.condition_type, rule.target_price
        length = int(target) if kind in ("average_cross_up", "average_cross_down", "new_high", "new_low") else 0
        series = self._bars(rule.instrument, rule.timeframe, max(120, length + 5), prices)
        if isinstance(series, str):
            return _Outcome(error=series)
        if series.end is None or len(series) < max(length + 2, 30):
            return _Outcome(error=f"There are too few {rule.timeframe} bars to check this alert.")
        closes, simulated = series.closes, series.data_class is DataClass.SIMULATED
        stamp = f"the {rule.timeframe} bar of {series.end:%d %b %H:%M} UTC"
        # A bar that had already closed when the alert was made does not count.
        calendar = self._md.resolve(rule.instrument).calendar
        if bar_close_time(series.end, series.timeframe, calendar) <= rule.created_at:
            return _Outcome(simulated=simulated)
        if kind in ("rsi_above", "rsi_below"):
            value = float(rsi(closes)[-1])
            hit = value >= target if kind == "rsi_above" else value <= target
            return _Outcome(hit, f"RSI is {value:.1f} on {stamp}.", value, simulated=simulated)
        if kind in ("average_cross_up", "average_cross_down"):
            average = sma(closes, length)
            crossed = crosses_above(closes, average) if kind == "average_cross_up" else crosses_below(closes, average)
            word = "above" if kind == "average_cross_up" else "below"
            message = f"The close moved {word} its {length}-bar average of {average[-1]:,.4f} on {stamp}."
            return _Outcome(bool(crossed[-1]), message, float(closes[-1]), simulated=simulated)
        if kind == "volume_spike":
            if not series.has_volume:
                return _Outcome(error="The source has no volume for this instrument.")
            ratio = float(relative_volume(series)[-1])
            if not np.isfinite(ratio):
                return _Outcome(error="There is no usual volume to compare with.")
            return _Outcome(
                ratio >= target, f"Volume was {ratio:.1f} times normal on {stamp}.", ratio, simulated=simulated
            )
        if kind == "new_high":
            level = float(series.highs[-length - 1 : -1].max())
            message = f"The close of {closes[-1]:,.4f} is above the {length}-bar high of {level:,.4f} on {stamp}."
            return _Outcome(bool(closes[-1] > level), message, float(closes[-1]), simulated=simulated)
        level = float(series.lows[-length - 1 : -1].min())
        message = f"The close of {closes[-1]:,.4f} is below the {length}-bar low of {level:,.4f} on {stamp}."
        return _Outcome(bool(closes[-1] < level), message, float(closes[-1]), simulated=simulated)


def _failure_category(rule: MonitorRuleRecord) -> str:
    return f"monitor:{rule.id}"[:32]


def _session_open(instrument: Instrument, moment: datetime) -> datetime:
    """Start of the session a price belongs to, so that its change is measured from the close before it."""
    calendar = instrument.calendar
    session = calendar.current_session(moment) or calendar.last_completed_session(moment)
    return session.open if session is not None else moment
