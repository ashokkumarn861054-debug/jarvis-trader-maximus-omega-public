"""Strategy templates: what each one bets on, its settings, and the position it wants after every closed bar.

A template is a hypothesis to be tested, not a recommendation. None of them is claimed to make money. Each says which
market conditions it was designed for, so that the regime filter can keep it out of the others.
"""

from __future__ import annotations

import hashlib
import inspect
import itertools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray, Timeframe
from core.exceptions import InvalidRequestError
from services.markets.calendars import TradingCalendar
from services.quantitative import indicators
from services.quantitative.arrays import crosses_above, crosses_below, lag, rolling_max, rolling_min, rolling_std
from services.quantitative.regimes import Regime
from services.quantitative.volume import relative_volume, session_ids, session_vwap
from services.research.rules import compile_rule

Params = Mapping[str, Any]


@dataclass(frozen=True)
class Signals:
    """What a strategy wants after each closed bar. The back-tester acts on it at the next bar's open.

    ``direction`` is 1 for long, -1 for short, and 0 for no position. ``stop_distance`` and ``target_distance`` are
    prices to add to or take from the entry price. A missing stop means that no trade is opened.
    """

    direction: np.ndarray
    stop_distance: FloatArray
    target_distance: FloatArray | None = None
    #: Close an open position when ``direction`` returns to 0. Otherwise it stays until its stop, target, or a reversal.
    exit_on_flat: bool = True
    max_bars: int | None = None
    #: Close everything on the last bar of the trading day.
    flat_at_close: bool = False


@dataclass(frozen=True)
class Parameter:
    name: str
    default: float
    choices: tuple[float, ...]
    low: float
    high: float
    description: str
    whole: bool = True

    def check(self, value: Any) -> float | int:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise InvalidRequestError(f"{self.name} must be a number.") from None
        if not self.low <= number <= self.high:
            raise InvalidRequestError(f"{self.name} must be between {self.low:g} and {self.high:g}.")
        if self.whole:
            if number != int(number):
                raise InvalidRequestError(f"{self.name} must be a whole number.")
            return int(number)
        return number


SignalFunction = Callable[[CandleSeries, Params, TradingCalendar], Signals]


@dataclass(frozen=True)
class StrategyTemplate:
    id: str
    name: str
    category: str
    hypothesis: str
    description: str
    signals: SignalFunction
    parameters: tuple[Parameter, ...] = ()
    #: Conditions the idea was designed for. Empty means any.
    regimes: frozenset[Regime] = frozenset()
    timeframes: tuple[Timeframe, ...] = ()
    needs_volume: bool = False
    warmup: int = 60
    limitations: tuple[str, ...] = ()
    #: Settings that are text instead of numbers, such as the rules of a custom strategy.
    text_settings: tuple[str, ...] = field(default=())

    def settings(self, given: Params | None = None) -> dict[str, Any]:
        """Defaults with the caller's changes, checked against the allowed ranges."""
        known = {p.name: p for p in self.parameters}
        values: dict[str, Any] = {p.name: p.check(p.default) for p in self.parameters}
        for name, value in (given or {}).items():
            if name in known:
                values[name] = known[name].check(value)
            elif name in self.text_settings:
                values[name] = str(value)
            else:
                raise InvalidRequestError(f"{self.name} has no setting called '{name}'.")
        missing = [name for name in self.text_settings if name not in values]
        if missing:
            raise InvalidRequestError(f"{self.name} needs: {', '.join(missing)}.")
        return values

    def grid(self, limit: int = 60) -> list[dict[str, Any]]:
        """Every combination of the listed choices. Used to tune on training data only."""
        names = [p.name for p in self.parameters]
        combinations = [
            self.settings(dict(zip(names, values, strict=True)))
            for values in itertools.product(*(p.choices for p in self.parameters))
        ]
        combinations = [c for c in combinations if _sensible(c)]
        if len(combinations) <= limit:
            return combinations
        step = len(combinations) / limit
        return [combinations[int(i * step)] for i in range(limit)]

    def run(self, series: CandleSeries, params: Params, calendar: TradingCalendar) -> Signals:
        if self.timeframes and series.timeframe not in self.timeframes:
            allowed = ", ".join(t.value for t in self.timeframes)
            raise InvalidRequestError(f"{self.name} is made for these bar sizes: {allowed}.")
        if self.needs_volume and not series.has_volume:
            raise InvalidRequestError(f"{self.name} needs traded volume, and {series.symbol} has none.")
        with np.errstate(divide="ignore", invalid="ignore"):
            return self.signals(series, params, calendar)

    @property
    def code_fingerprint(self) -> str:
        """Changes when the strategy's code changes, so an old result is never mistaken for a new one."""
        return hashlib.sha256(inspect.getsource(self.signals).encode()).hexdigest()[:16]

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.id,
            "name": self.name,
            "category": self.category,
            "hypothesis": self.hypothesis,
            "description": self.description,
            "parameters": [
                {
                    "name": p.name, "default": p.default, "low": p.low, "high": p.high,
                    "whole_number": p.whole, "description": p.description,
                }
                for p in self.parameters
            ],
            "text_settings": list(self.text_settings),
            "designed_for": sorted(r.value for r in self.regimes),
            "timeframes": [t.value for t in self.timeframes],
            "needs_volume": self.needs_volume,
            "limitations": list(self.limitations),
            "code_fingerprint": self.code_fingerprint,
            "default_risk_per_trade_pct": 0.01,
        }  # fmt: skip


def _sensible(params: Params) -> bool:
    return "fast" not in params or "slow" not in params or params["fast"] < params["slow"]


# Shared pieces --------------------------------------------------------------------------------------------


def _atr(series: CandleSeries, period: int = 14) -> FloatArray:
    return indicators.atr(series.highs, series.lows, series.closes, period)


def _hold(enter: np.ndarray, leave: np.ndarray) -> np.ndarray:
    """1 from the bar where ``enter`` is true until the bar where ``leave`` is true."""
    out = np.zeros(len(enter), dtype=np.int8)
    holding = False
    for i in range(len(enter)):
        if holding and leave[i]:
            holding = False
        elif not holding and enter[i] and not leave[i]:
            holding = True
        out[i] = holding
    return out


def _both(long: np.ndarray, short: np.ndarray) -> np.ndarray:
    return np.where(long > 0, 1, np.where(short > 0, -1, 0)).astype(np.int8)


_STOP = Parameter("stop_atr", 2.0, (1.5, 2.0, 3.0), 0.5, 10.0, "Stop distance in average ranges", False)


# Trend following ------------------------------------------------------------------------------------------


def _ema_crossover(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    fast, slow = indicators.ema(s.closes, p["fast"]), indicators.ema(s.closes, p["slow"])
    direction = np.where(fast > slow, 1, np.where(fast < slow, -1, 0)).astype(np.int8)
    return Signals(direction, p["stop_atr"] * _atr(s))


def _supertrend(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    trend = indicators.supertrend(s.highs, s.lows, s.closes, p["period"], p["multiple"])
    direction = np.nan_to_num(trend.direction).astype(np.int8)
    # The indicator's own line is the stop. A floor keeps it from sitting inside ordinary noise.
    return Signals(direction, np.maximum(np.abs(s.closes - trend.line), 0.5 * _atr(s)))


# Momentum -------------------------------------------------------------------------------------------------


def _time_series_momentum(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    gain = s.closes / lag(s.closes, p["lookback"]) - 1.0
    noise = rolling_std(np.concatenate([[np.nan], np.diff(np.log(s.closes))]), 20)
    threshold = p["threshold"] * noise * np.sqrt(p["lookback"])
    direction = np.where(gain > threshold, 1, np.where(gain < -threshold, -1, 0)).astype(np.int8)
    return Signals(direction, p["stop_atr"] * _atr(s))


def _macd_momentum(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    macd = indicators.macd(s.closes, p["fast"], p["slow"], 9)
    trend = indicators.ema(s.closes, 100)
    long = (macd.histogram > 0) & (macd.line > 0) & (s.closes > trend)
    short = (macd.histogram < 0) & (macd.line < 0) & (s.closes < trend)
    return Signals(_both(long, short), p["stop_atr"] * _atr(s))


# Mean reversion -------------------------------------------------------------------------------------------


def _rsi_reversion(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    value = indicators.rsi(s.closes, p["period"])
    long = _hold(value < p["oversold"], value > 50.0)
    short = _hold(value > 100.0 - p["oversold"], value < 50.0)
    return Signals(_both(long, short), p["stop_atr"] * _atr(s), max_bars=p["max_bars"])


def _bollinger_reversion(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    bands = indicators.bollinger(s.closes, p["period"], p["deviations"])
    long = _hold(s.closes < bands.lower, s.closes >= bands.middle)
    short = _hold(s.closes > bands.upper, s.closes <= bands.middle)
    return Signals(_both(long, short), p["stop_atr"] * _atr(s), max_bars=2 * p["period"])


# Breakout -------------------------------------------------------------------------------------------------


def _channel_breakout(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    # The channel ends one bar back. Including this bar would compare it with itself.
    top, bottom = lag(rolling_max(s.highs, p["channel"])), lag(rolling_min(s.lows, p["channel"]))
    leave = max(2, p["channel"] // 2)
    long = _hold(s.closes > top, s.closes < lag(rolling_min(s.lows, leave)))
    short = _hold(s.closes < bottom, s.closes > lag(rolling_max(s.highs, leave)))
    return Signals(_both(long, short), p["stop_atr"] * _atr(s))


def _squeeze_breakout(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    bands = indicators.bollinger(s.closes, p["period"], 2.0)
    channel = indicators.keltner(s.highs, s.lows, s.closes, p["period"], 1.5)
    quiet = (bands.upper < channel.upper) & (bands.lower > channel.lower)
    was_quiet = np.nan_to_num(lag(rolling_max(quiet.astype(float), 5))) > 0
    long = _hold(was_quiet & (s.closes > channel.upper), s.closes < bands.middle)
    short = _hold(was_quiet & (s.closes < channel.lower), s.closes > bands.middle)
    return Signals(_both(long, short), p["stop_atr"] * _atr(s))


# Short term -----------------------------------------------------------------------------------------------


def _scalping_reversion(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    distance = indicators.zscore(s.closes, p["period"])
    unit = _atr(s)
    long, short = distance < -p["entry"], distance > p["entry"]
    return Signals(
        _both(long, short), 1.5 * unit, 1.0 * unit, exit_on_flat=False, max_bars=p["max_bars"], flat_at_close=True
    )


def _opening_range(s: CandleSeries, p: Params, c: TradingCalendar) -> Signals:
    days = session_ids(s, c)
    count = len(s)
    direction = np.zeros(count, dtype=np.int8)
    stop = np.full(count, np.nan)
    highs, lows, closes = s.highs, s.lows, s.closes
    window = timedelta(minutes=p["minutes"])
    starts = np.flatnonzero(np.concatenate([[True], days[1:] != days[:-1]]))
    for start, end in zip(starts, [*starts[1:], count], strict=True):
        opened = s.candles[start].timestamp
        stamps = [candle.timestamp for candle in s.candles[start:end]]
        inside = sum(1 for stamp in stamps if stamp - opened < window)
        if inside == 0 or inside >= end - start:
            continue
        top, bottom = float(np.max(highs[start : start + inside])), float(np.min(lows[start : start + inside]))
        side = 0
        for i in range(start + inside, end):
            if side == 0:
                side = 1 if closes[i] > top else -1 if closes[i] < bottom else 0
            elif (side == 1 and closes[i] < bottom) or (side == -1 and closes[i] > top):
                break
            direction[i] = side
            stop[i] = top - bottom
    return Signals(direction, stop, p["target"] * stop, exit_on_flat=True, flat_at_close=True)


def _vwap_reversion(s: CandleSeries, p: Params, c: TradingCalendar) -> Signals:
    bands = session_vwap(s, c, p["deviations"])
    days = session_ids(s, c)
    position_in_day = np.arange(len(s)) - np.maximum.accumulate(
        np.where(np.concatenate([[True], days[1:] != days[:-1]]), np.arange(len(s)), 0)
    )
    ready = position_in_day >= 6
    new_day = np.concatenate([[True], days[1:] != days[:-1]])
    long = _hold(ready & (s.closes < bands.lower), new_day | (s.closes >= bands.vwap))
    short = _hold(ready & (s.closes > bands.upper), new_day | (s.closes <= bands.vwap))
    return Signals(_both(long, short), p["stop_atr"] * _atr(s), flat_at_close=True)


# Swing and position ---------------------------------------------------------------------------------------


def _swing_pullback(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    trend = indicators.sma(s.closes, p["trend"])
    dip = indicators.rsi(s.closes, 2)
    short_average = indicators.sma(s.closes, 5)
    rising = trend > lag(trend, 5)
    falling = trend < lag(trend, 5)
    long = _hold((s.closes > trend) & rising & (dip < p["dip"]), s.closes > short_average)
    short = _hold((s.closes < trend) & falling & (dip > 100 - p["dip"]), s.closes < short_average)
    return Signals(_both(long, short), p["stop_atr"] * _atr(s), max_bars=10)


def _position_trend(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    average = indicators.sma(s.closes, p["average"])
    band = p["band"] / 100.0
    long = _hold(s.closes > average * (1 + band), s.closes < average * (1 - band))
    return Signals(long.astype(np.int8), p["stop_atr"] * _atr(s, 20))


def _volume_breakout(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    top, bottom = lag(rolling_max(s.closes, p["channel"])), lag(rolling_min(s.closes, p["channel"]))
    busy = relative_volume(s, 20) > p["volume"]
    leave = indicators.ema(s.closes, 10)
    long = _hold(busy & (s.closes > top), crosses_below(s.closes, leave))
    short = _hold(busy & (s.closes < bottom), crosses_above(s.closes, leave))
    return Signals(_both(long, short), p["stop_atr"] * _atr(s))


def _custom(s: CandleSeries, p: Params, _c: TradingCalendar) -> Signals:
    enter, leave = compile_rule(p["entry_rule"]), compile_rule(p["exit_rule"])
    held = _hold(enter.evaluate(s), leave.evaluate(s))
    side = -1 if p["short"] else 1
    return Signals((held * side).astype(np.int8), p["stop_atr"] * _atr(s))


_INTRADAY = (Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.M30, Timeframe.H1)
_FAST = (Timeframe.M1, Timeframe.M5)
_SLOW = (Timeframe.D1, Timeframe.W1)
_CROWDED = "Widely known, so any edge may already be gone."


def _p(
    name: str, default: float, choices: Sequence[float], low: float, high: float, text: str, whole: bool = True
) -> Parameter:  # noqa: E501
    return Parameter(name, default, tuple(choices), low, high, text, whole)


TEMPLATES: dict[str, StrategyTemplate] = {
    t.id: t
    for t in (
        StrategyTemplate(
            "ema_crossover", "Moving-average crossover", "trend_following",
            "Prices that have started to move keep moving long enough to pay for the false starts.",
            "Long while the fast average is above the slow one, short while it is below.",
            _ema_crossover,
            (
                _p("fast", 10, (5, 10, 20), 2, 100, "Bars in the fast average"),
                _p("slow", 25, (25, 50, 100), 5, 400, "Bars in the slow average"),
                _STOP,
            ),
            frozenset({Regime.TRENDING}), warmup=110,
            limitations=(_CROWDED, "Loses steadily while a market moves sideways."),
        ),
        StrategyTemplate(
            "supertrend_follow", "Supertrend", "trend_following",
            "A trend is intact until price gives back a set number of average ranges.",
            "Follows the Supertrend line and uses it as the stop.",
            _supertrend,
            (
                _p("period", 10, (7, 10, 14), 3, 50, "Bars in the average range"),
                _p("multiple", 3.0, (2.0, 3.0, 4.0), 1.0, 8.0, "Line distance in average ranges", False),
            ),
            frozenset({Regime.TRENDING, Regime.HIGH_VOLATILITY}), warmup=60,
            limitations=(_CROWDED,),
        ),
        StrategyTemplate(
            "time_series_momentum", "Time-series momentum", "momentum",
            "A market that rose over the past months is more likely to rise over the next one.",
            "Trades in the direction of the past return when it is large compared with ordinary noise.",
            _time_series_momentum,
            (
                _p("lookback", 60, (20, 60, 120), 5, 260, "Bars over which the return is measured"),
                _p("threshold", 0.5, (0.25, 0.5, 1.0), 0.0, 3.0, "Size of the move, in ordinary noise", False),
                _STOP,
            ),
            frozenset({Regime.TRENDING, Regime.LOW_VOLATILITY}), warmup=130,
            limitations=("Suffers sharp losses when markets turn suddenly.", _CROWDED),
        ),
        StrategyTemplate(
            "macd_momentum", "MACD momentum", "momentum",
            "Acceleration in the direction of the longer trend continues for a while.",
            "Trades while MACD, its histogram, and the 100-bar average agree.",
            _macd_momentum,
            (
                _p("fast", 12, (8, 12), 3, 50, "Bars in the fast average"),
                _p("slow", 26, (21, 26, 35), 10, 120, "Bars in the slow average"),
                _STOP,
            ),
            frozenset({Regime.TRENDING}), warmup=130, limitations=(_CROWDED,),
        ),
        StrategyTemplate(
            "rsi_mean_reversion", "RSI reversal", "mean_reversion",
            "Short, fast moves partly reverse because they were driven by impatient orders.",
            "Buys when RSI is low and leaves when it is back at 50. The reverse for shorts.",
            _rsi_reversion,
            (
                _p("period", 14, (7, 14), 2, 50, "Bars in RSI"),
                _p("oversold", 30, (20, 25, 30, 35), 5, 45, "RSI level that counts as oversold"),
                _p("max_bars", 20, (10, 20), 1, 200, "Longest time in a trade"),
                _STOP,
            ),
            frozenset({Regime.RANGING, Regime.LOW_VOLATILITY}), warmup=60,
            limitations=("Buys into falling markets, so a trend produces a run of losses.", _CROWDED),
        ),
        StrategyTemplate(
            "bollinger_reversion", "Bollinger band reversal", "mean_reversion",
            "In a sideways market, price returns to its average after an unusual distance from it.",
            "Buys below the lower band and leaves at the middle. The reverse for shorts.",
            _bollinger_reversion,
            (
                _p("period", 20, (10, 20, 30), 5, 100, "Bars in the bands"),
                _p("deviations", 2.0, (1.5, 2.0, 2.5), 1.0, 4.0, "Band distance in standard deviations", False),
                _STOP,
            ),
            frozenset({Regime.RANGING}), warmup=60,
            limitations=("Fails when a new trend starts, because the band is then crossed for a reason.",),
        ),
        StrategyTemplate(
            "breakout_atr", "Channel breakout", "breakout",
            "A close beyond the recent range shows that one side has run out of orders.",
            "Enters on a close outside the past channel and leaves on a close beyond the half-length channel.",
            _channel_breakout,
            (
                _p("channel", 20, (10, 20, 40, 55), 3, 250, "Bars in the channel"),
                _STOP,
            ),
            frozenset({Regime.TRENDING, Regime.LOW_VOLATILITY}), warmup=70,
            limitations=("Most breakouts fail. Results depend on a few large winners.", _CROWDED),
        ),
        StrategyTemplate(
            "squeeze_breakout", "Volatility squeeze", "breakout",
            "Unusually quiet periods end in larger moves.",
            "Enters when price leaves the Keltner channel after the Bollinger bands were inside it.",
            _squeeze_breakout,
            (_p("period", 20, (15, 20, 30), 10, 60, "Bars in both channels"), _STOP),
            frozenset({Regime.LOW_VOLATILITY, Regime.RANGING}), warmup=80,
            limitations=("Says nothing about direction before the move starts. Few trades, so weak evidence.",),
        ),
        StrategyTemplate(
            "volume_breakout", "Breakout with volume", "breakout",
            "A new high matters more when many shares changed hands on the way.",
            "Enters on a new closing extreme with heavy volume and leaves at the 10-bar average.",
            _volume_breakout,
            (
                _p("channel", 20, (10, 20, 50), 5, 250, "Bars in the closing range"),
                _p("volume", 1.5, (1.2, 1.5, 2.0), 1.0, 10.0, "Volume compared with its 20-bar average", False),
                _STOP,
            ),
            frozenset({Regime.TRENDING, Regime.HIGH_VOLATILITY}), needs_volume=True, warmup=70,
            limitations=("Index and currency series have no real volume, so it cannot run on them.",),
        ),
        StrategyTemplate(
            "scalping_reversion", "Scalping reversal", "scalping",
            "Very short price spikes are partly noise from the spread and from single large orders.",
            "Fades unusual distances from a short average with a tight target, inside one trading day.",
            _scalping_reversion,
            (
                _p("period", 20, (10, 20, 40), 5, 120, "Bars in the average"),
                _p("entry", 2.5, (2.0, 2.5, 3.0), 1.0, 6.0, "Distance in standard deviations", False),
                _p("max_bars", 10, (5, 10, 20), 1, 60, "Longest time in a trade"),
            ),
            frozenset({Regime.RANGING}), timeframes=_FAST, warmup=60,
            limitations=(
                "The target is about one average range, so costs decide the result.",
                "Bars cannot show queue position or the order of prices inside a bar. Live results would be worse.",
            ),
        ),
        StrategyTemplate(
            "opening_range_breakout", "Opening range breakout", "intraday",
            "The first minutes collect overnight news, and leaving their range shows which side won.",
            "Trades a close outside the opening range once a day, with the range as the stop. Flat at the close.",
            _opening_range,
            (
                _p("minutes", 30, (15, 30, 60), 5, 120, "Length of the opening range in minutes"),
                _p("target", 2.0, (1.0, 2.0, 3.0), 0.5, 10.0, "Target in opening ranges", False),
            ),
            frozenset({Regime.TRENDING, Regime.HIGH_VOLATILITY}), timeframes=_INTRADAY, warmup=20,
            limitations=("At most one trade a day, so a year is a small sample.", _CROWDED),
        ),
        StrategyTemplate(
            "vwap_reversion", "Return to VWAP", "intraday",
            "Large orders are benchmarked to the day's average price, which pulls price back towards it.",
            "Buys below the lower VWAP band and leaves at VWAP. The reverse for shorts. Flat at the close.",
            _vwap_reversion,
            (
                _p("deviations", 2.0, (1.5, 2.0, 2.5), 0.5, 5.0, "Band distance in standard deviations", False),
                _STOP,
            ),
            frozenset({Regime.RANGING, Regime.LOW_VOLATILITY}), timeframes=_INTRADAY, needs_volume=True, warmup=30,
            limitations=("On trending days price never returns, and each entry loses.",),
        ),
        StrategyTemplate(
            "swing_pullback", "Pullback in a trend", "swing",
            "Short dips inside a rising market are bought by those who missed the move.",
            "Buys a sharp two-day dip above a rising average and leaves on the first recovery.",
            _swing_pullback,
            (
                _p("trend", 100, (50, 100, 200), 20, 300, "Bars in the trend average"),
                _p("dip", 10, (5, 10, 20), 1, 40, "Two-bar RSI that counts as a dip"),
                _p("stop_atr", 3.0, (2.0, 3.0), 0.5, 10.0, "Stop distance in average ranges", False),
            ),
            frozenset({Regime.TRENDING}), warmup=210,
            limitations=("Many small gains and occasional large losses.", _CROWDED),
        ),
        StrategyTemplate(
            "position_trend", "Long-term trend filter", "position",
            "Holding only above the long average avoids part of the deepest falls.",
            "Long above the average by a set band, otherwise in cash. Never short.",
            _position_trend,
            (
                _p("average", 200, (100, 150, 200), 50, 400, "Bars in the average"),
                _p("band", 1.0, (0.0, 1.0, 3.0), 0.0, 10.0, "Distance beyond the average in percent", False),
                _p("stop_atr", 6.0, (4.0, 6.0, 8.0), 2.0, 20.0, "Stop distance in average ranges", False),
            ),
            frozenset({Regime.TRENDING}), timeframes=_SLOW, warmup=210,
            limitations=("A handful of trades in ten years. Usually trails the market while it rises.",),
        ),
        StrategyTemplate(
            "custom_rule", "Your own rule", "custom",
            "Whatever the rules say. Write the reason down before testing it.",
            "Enters when the entry rule is true and leaves when the exit rule is true.",
            _custom, (_STOP, _p("short", 0, (0,), 0, 1, "1 to sell short instead of buying")), warmup=20,
            text_settings=("entry_rule", "exit_rule"),
            limitations=("Trying many rules until one looks good produces results that do not last.",),
        ),
    )
}  # fmt: skip


def get_template(strategy_id: str) -> StrategyTemplate:
    template = TEMPLATES.get(strategy_id)
    if template is None:
        raise InvalidRequestError(
            f"There is no strategy called '{strategy_id[:40]}'. Use one of: {', '.join(TEMPLATES)}."
        )
    return template
