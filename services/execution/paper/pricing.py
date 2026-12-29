"""Everything the paper account needs to know about prices, gathered before a transaction starts."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.contracts.market import CandleSeries, Timeframe
from core.contracts.schemas import MarketQuote, OHLCVCandle, OrderSide
from core.contracts.vocabulary import DataClass
from core.exceptions import ApexError, InvalidRequestError, ProviderUnavailableError
from infrastructure.database.models import DemoOrderRecord
from services.execution.costs import trading_costs
from services.execution.reference import ReferenceStats, one_day_shock, reference_stats, return_correlation
from services.market_data.service import MarketDataService
from services.markets.calendars import TradingCalendar
from services.markets.instruments import Instrument

_STEPS = (Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.D1)
_MAX_BARS = 1_500
#: A gap this short between a trade and the first full bar is covered by watching the live price.
_TOLERATED_GAP_SECONDS = 900.0


@dataclass(frozen=True)
class Mark:
    """A price for valuing or trading a position, with the rates into the account currency."""

    instrument: Instrument
    quote: MarketQuote
    fx_rate: float
    #: Rate for charges, which some markets quote in another currency than the price.
    cost_currency: str
    cost_fx_rate: float

    @property
    def is_simulated(self) -> bool:
        return self.quote.data_class is DataClass.SIMULATED

    @property
    def is_live(self) -> bool:
        """Whether the source gives prices during the session, rather than only a daily close."""
        return self.quote.data_class in (DataClass.LIVE, DataClass.DELAYED, DataClass.SIMULATED)

    @property
    def can_trade_now(self) -> bool:
        return self.is_live and bool(self.quote.session_open) and not self.quote.is_stale

    @property
    def is_waiting_for_data(self) -> bool:
        """The market is open but the price is out of date, so nothing should be decided on it."""
        return self.is_live and bool(self.quote.session_open) and self.quote.is_stale

    @property
    def half_spread(self) -> float:
        return max(0.0, self.quote.ask - self.quote.bid) / 2.0

    def entry_price(self, side: OrderSide) -> float:
        return self.quote.ask if side is OrderSide.BUY else self.quote.bid

    def exit_price(self, side: OrderSide) -> float:
        return self.quote.bid if side is OrderSide.BUY else self.quote.ask


@dataclass(frozen=True)
class TimedBar:
    start: datetime
    end: datetime
    candle: OHLCVCandle


@dataclass(frozen=True)
class BarWalk:
    """Completed bars after a moment in time."""

    bars: tuple[TimedBar, ...] = ()
    #: Set when no source has prices for part of the period, so stops in it could not be checked.
    unchecked_from: datetime | None = None
    unchecked_until: datetime | None = None


@dataclass(frozen=True)
class SharedMoves:
    """How the things an account holds have moved, alone and together with one instrument."""

    #: A very bad day for each symbol, as a fraction of its price.
    shocks: Mapping[str, float] = field(default_factory=dict)
    #: Correlation of daily moves with the instrument. A symbol that is missing had too little history.
    correlations: Mapping[str, float] = field(default_factory=dict)


def open_seconds(calendar: TradingCalendar, start: datetime, end: datetime) -> float:
    """Seconds the venue was open between two moments."""
    if end <= start:
        return 0.0
    total = 0.0
    for session in calendar.sessions_between(start.date() - timedelta(days=1), end.date() + timedelta(days=1)):
        total += max(0.0, (min(end, session.close) - max(start, session.open)).total_seconds())
    return total


def is_simulated(order: DemoOrderRecord) -> bool:
    return order.data_class == DataClass.SIMULATED.value


class PriceDesk:
    def __init__(self, market_data: MarketDataService, clock: Callable[[], datetime]) -> None:
        self._md = market_data
        self._clock = clock

    def resolve(self, symbol: str) -> Instrument:
        return self._md.resolve(symbol)

    def mark(self, symbol: str, currency: str, *, simulated: bool | None = None) -> Mark:
        """Price a symbol. ``simulated=None`` accepts either kind; otherwise the kind must match.

        A position opened on real prices is never valued with a simulated one, or the other way round.
        """
        instrument = self._md.resolve(symbol)
        if simulated is None:
            quote = self._md.get_quote(symbol)
        else:
            quote = self._md.get_quote(symbol, allow_simulated=simulated, simulated_only=simulated)
        converter = self._md.converter(simulated=quote.data_class is DataClass.SIMULATED)
        rate = converter.rate(instrument.quote_currency, currency).rate
        cost_currency = trading_costs(instrument, OrderSide.BUY, instrument.min_quantity, quote.mid).currency
        cost_rate = rate if cost_currency == instrument.quote_currency else converter.rate(cost_currency, currency).rate
        return Mark(instrument, quote, rate, cost_currency, cost_rate)

    def marks(self, orders: Iterable[DemoOrderRecord], currency: str) -> tuple[dict[str, Mark], dict[str, str]]:
        """Prices for every order's instrument, and the reason for each one that could not be priced."""
        marks: dict[str, Mark] = {}
        problems: dict[str, str] = {}
        for order in orders:
            if order.instrument in marks or order.instrument in problems:
                continue
            try:
                marks[order.instrument] = self.mark(order.instrument, currency, simulated=is_simulated(order))
            except ApexError as exc:
                problems[order.instrument] = exc.message
        return marks, problems

    def _candles(
        self, symbol: str, timeframe: Timeframe, count: int, *, simulated: bool, end: datetime | None = None
    ) -> CandleSeries | None:
        try:
            return self._md.get_candles(
                symbol, timeframe, count, end=end, allow_simulated=simulated, simulated_only=simulated
            )
        except (ProviderUnavailableError, InvalidRequestError):
            return None

    def reference(self, instrument: Instrument, *, simulated: bool) -> ReferenceStats:
        daily = self._candles(instrument.symbol, Timeframe.D1, 250, simulated=simulated)
        if daily is None:
            return ReferenceStats()
        return reference_stats(daily, instrument.calendar.periods_per_year(Timeframe.D1))

    def shared_moves(self, instrument: Instrument, held: Iterable[str], *, simulated: bool) -> SharedMoves:
        """Daily moves of everything held, compared with ``instrument``."""
        shocks: dict[str, float] = {}
        correlations: dict[str, float] = {}
        own = self._candles(instrument.symbol, Timeframe.D1, 250, simulated=simulated)
        for symbol in dict.fromkeys(held):
            series = own if symbol == instrument.symbol else None
            if series is None:
                series = self._candles(symbol, Timeframe.D1, 250, simulated=simulated)
            if series is None:
                continue
            shock = one_day_shock(series.closes)
            if shock is not None:
                shocks[symbol] = shock
            together = 1.0 if series is own else return_correlation(own, series) if own is not None else None
            if together is not None:
                correlations[symbol] = together
        return SharedMoves(shocks, correlations)

    def close_before(self, instrument: Instrument, moment: datetime, *, simulated: bool) -> float | None:
        """Close of the last session that had ended by ``moment``."""
        daily = self._candles(instrument.symbol, Timeframe.D1, 250, simulated=simulated)
        if daily is None:
            return None
        for candle in reversed(daily.candles):
            session = instrument.calendar.session(candle.timestamp.date())
            if session is not None and session.close <= moment:
                return candle.close
        return None

    def close_on(self, instrument: Instrument, moment: datetime, *, simulated: bool) -> float | None:
        """What the daily history now shows as the close of the session that contains ``moment``."""
        daily = self._candles(instrument.symbol, Timeframe.D1, 250, simulated=simulated)
        if daily is None:
            return None
        for candle in reversed(daily.candles):
            session = instrument.calendar.session(candle.timestamp.date())
            if session is not None and session.open <= moment < session.close:
                return candle.close
        return None

    def bars_since(self, instrument: Instrument, since: datetime, *, simulated: bool) -> BarWalk:
        """Completed bars that started at or after ``since``, in the finest detail that reaches back that far."""
        now = self._clock()
        calendar = instrument.calendar
        if open_seconds(calendar, since, now) < 60:
            return BarWalk()
        fallback: tuple[TimedBar, ...] = ()
        for tf in _STEPS:
            unit = float(tf.seconds) if tf.is_intraday else calendar.session_seconds()
            count = int(open_seconds(calendar, since, now) // unit) + 2
            if count > _MAX_BARS:
                continue
            series = self._candles(instrument.symbol, tf, count, simulated=simulated)
            if series is None:
                continue
            bars = tuple(b for b in _timed(series, instrument) if b.start >= since)
            first = bars[0].start if bars else now
            missing = open_seconds(calendar, since, first)
            if missing >= unit:
                # This source does not reach back to ``since``. Remember it in case nothing does better.
                if bars and (not fallback or bars[0].start < fallback[0].start):
                    fallback = bars
                continue
            if missing > 60 and tf is not Timeframe.M1:
                bars = self._bridge(instrument, since, first, simulated=simulated) + bars
            return self._with_gap(calendar, tf, since, bars[0].start if bars else now, bars)
        first = fallback[0].start if fallback else now
        return BarWalk(fallback, unchecked_from=since, unchecked_until=first)

    @staticmethod
    def _with_gap(
        calendar: TradingCalendar, tf: Timeframe, since: datetime, first: datetime, bars: tuple[TimedBar, ...]
    ) -> BarWalk:
        """Report a stretch at the start that no bar will ever cover, if it is long enough to matter."""
        until = first
        if not tf.is_intraday:
            session = calendar.current_session(since)
            if session is None or session.open == since:
                # Every session since then has, or will have, its own daily bar.
                return BarWalk(bars)
            until = min(first, session.close)
        if open_seconds(calendar, since, until) <= _TOLERATED_GAP_SECONDS:
            return BarWalk(bars)
        return BarWalk(bars, unchecked_from=since, unchecked_until=until)

    def _bridge(
        self, instrument: Instrument, since: datetime, until: datetime, *, simulated: bool
    ) -> tuple[TimedBar, ...]:
        """Fine bars for the partial period before the first full coarse bar."""
        for tf in (Timeframe.M1, Timeframe.M5, Timeframe.M15):
            count = int(open_seconds(instrument.calendar, since, until) // tf.seconds) + 2
            series = self._candles(
                instrument.symbol, tf, count, simulated=simulated, end=until - timedelta(seconds=tf.seconds)
            )
            if series is None:
                continue
            bars = tuple(b for b in _timed(series, instrument) if since <= b.start and b.end <= until)
            if bars:
                return bars
        return ()


def _timed(series: CandleSeries, instrument: Instrument) -> list[TimedBar]:
    if series.timeframe.is_intraday:
        length = series.timeframe.delta
        return [TimedBar(c.timestamp, c.timestamp + length, c) for c in series.candles]
    out: list[TimedBar] = []
    for candle in series.candles:
        session = instrument.calendar.session(candle.timestamp.date())
        if session is not None:
            out.append(TimedBar(session.open, session.close, candle))
    return out
