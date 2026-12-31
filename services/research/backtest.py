"""Event-driven back-test of one strategy on one instrument.

The rules, in the order they are applied to every bar:

1. What the strategy wanted at the last close is done at this bar's open, at a price made worse by half the spread,
   slippage, and market impact.
2. Stops and targets are checked inside the bar, starting with the bar of entry. A gap through a stop fills at the
   open. If a bar contains both the stop and the target, the stop is assumed to have come first.
3. Day-trading strategies are closed at the last bar of the session.
4. The account is valued at the close, open position included.

The paper account uses the same fill, cost, and slippage functions.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from typing import Any

import numpy as np
from scipy import stats

from core.contracts.market import CandleSeries, FloatArray, finite_or_none
from core.contracts.schemas import OrderSide
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.execution.costs import Product, assumed_spread, cost_in_quote_currency, holding_rates, trading_costs
from services.execution.fills import BarFill, estimate_slippage, exit_on_bar
from services.markets.calendars import TradingCalendar
from services.markets.instruments import Instrument
from services.quantitative.arrays import lag, rolling_mean, rolling_std
from services.quantitative.portfolio import round_down
from services.quantitative.regimes import regime_history
from services.quantitative.tails import drawdown, expected_shortfall, historical_var
from services.quantitative.volume import session_ids
from services.research.strategies import Params, Signals, StrategyTemplate

#: Fewer trades than this cannot separate skill from luck, whatever the other numbers say.
MINIMUM_TRADES = 30


@dataclass(frozen=True)
class BacktestConfig:
    """Assumptions of a back-test. Money is in the instrument's own currency."""

    initial_capital: float = 1_000_000.0
    risk_per_trade: float = 0.01
    max_leverage: float = 1.0
    #: ``None`` follows the instrument: Indian shares and spot coins cannot be held short overnight.
    allow_short: bool | None = None
    #: Full spread in price units. ``None`` assumes the instrument's usual spread.
    spread: float | None = None
    #: Extra commission per unit of quantity on each side, on top of the instrument's cost model.
    extra_commission: float = 0.0
    #: Replaces the instrument's cost model with a fixed commission per unit on each side.
    fixed_commission: float | None = None
    #: Largest share of the usual daily volume one order may take.
    participation_limit: float = 0.05
    impact_coefficient: float = 1.0
    #: Multiplies spread, slippage, impact, and charges. Used to see how much cost the idea can carry.
    cost_multiple: float = 1.0
    #: Yearly rate for borrowed money, for something sold short, and for holding a currency pair. ``None`` uses the
    #: published or assumed rate of the market.
    holding_rate: float | None = None
    regime_filter: bool = False

    def __post_init__(self) -> None:
        checks = (
            (100.0 <= self.initial_capital <= 1e12, "Initial capital must be between 100 and 1,000,000,000,000."),
            (0.0 < self.risk_per_trade <= 0.05, "Risk per trade must be above 0% and at most 5%."),
            (0.0 < self.max_leverage <= 30.0, "Leverage must be above 0 and at most 30."),
            (self.spread is None or self.spread >= 0.0, "The spread cannot be negative."),
            (0.0 < self.participation_limit <= 1.0, "The volume share must be above 0% and at most 100%."),
            (0.0 <= self.cost_multiple <= 10.0, "The cost multiple must be between 0 and 10."),
            (self.impact_coefficient >= 0.0 and self.extra_commission >= 0.0, "Costs cannot be negative."),
            (self.fixed_commission is None or self.fixed_commission >= 0.0, "Costs cannot be negative."),
            (self.holding_rate is None or 0.0 <= self.holding_rate <= 1.0, "Use 0% to 100% a year for holding costs."),
        )
        for passed, message in checks:
            if not passed:
                raise InvalidRequestError(message)

    def as_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True)
class Trade:
    side: int
    quantity: float
    entry_bar: int
    exit_bar: int
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    gross: float
    costs: float
    #: Loss that the stop was meant to limit the trade to, in money.
    planned_risk: float
    reason: str
    regime: str
    equity_before: float
    #: The part of ``costs`` that was paid for keeping the position overnight.
    holding: float = 0.0

    @property
    def net(self) -> float:
        return self.gross - self.costs

    @property
    def r_multiple(self) -> float:
        return self.net / self.planned_risk if self.planned_risk > 0 else 0.0

    @property
    def left_at_open(self) -> bool:
        return self.reason in ("signal", "reversal", "time_limit") or self.reason.endswith("_gap")

    @property
    def return_on_equity(self) -> float:
        return self.net / self.equity_before

    def as_dict(self) -> dict[str, Any]:
        return {
            "side": "long" if self.side > 0 else "short",
            "quantity": self.quantity,
            "entry_time": self.entry_time.isoformat(),
            "exit_time": self.exit_time.isoformat(),
            "entry_price": round(self.entry_price, 6),
            "exit_price": round(self.exit_price, 6),
            "bars": self.exit_bar - self.entry_bar + 1,
            "net_profit": round(self.net, 2),
            "costs": round(self.costs, 2),
            "holding_costs": round(self.holding, 2),
            "r_multiple": round(self.r_multiple, 3),
            "reason": self.reason,
            "regime": self.regime,
        }


@dataclass(frozen=True)
class BacktestResult:
    """Everything a back-test produced. ``equity[0]`` is the starting capital, then one value per bar."""

    symbol: str
    strategy_id: str
    params: dict[str, Any]
    config: BacktestConfig
    trades: tuple[Trade, ...]
    equity: FloatArray
    held: np.ndarray
    traded_value: float
    first_bar: int
    last_bar: int
    periods_per_year: float
    skipped: dict[str, int]
    ambiguous_bars: int
    closes: FloatArray = field(repr=False)
    regimes: np.ndarray = field(repr=False)
    #: What kept an entry below the smallest order: ``money``, ``volume``, or ``risk``.
    too_small_for: dict[str, int] = field(default_factory=dict)

    @property
    def returns(self) -> FloatArray:
        return np.asarray(np.diff(self.equity) / self.equity[:-1], dtype=np.float64)

    def metrics(self) -> dict[str, Any]:
        years = max(len(self.equity) - 1, 1) / self.periods_per_year
        out = performance(self.equity, [t.net for t in self.trades], self.periods_per_year)
        costs = sum(t.costs for t in self.trades)
        gross_gain = sum(t.gross for t in self.trades if t.gross > 0)
        multiples = [t.r_multiple for t in self.trades]
        lengths = [t.exit_bar - t.entry_bar + 1 for t in self.trades]
        share = 100.0 * costs / gross_gain if gross_gain else None
        out.update(
            {
                "average_r": finite_or_none(float(np.mean(multiples)), 4) if multiples else None,
                "avg_trade_duration_bars": round(float(np.mean(lengths)), 2) if lengths else None,
                "exposure_pct": round(100.0 * float(np.mean(self.held)), 2) if len(self.held) else 0.0,
                "yearly_turnover": round(self.traded_value / float(np.mean(self.equity)) / years, 3),
                "total_costs": round(costs, 2),
                "holding_costs": round(sum(t.holding for t in self.trades), 2),
                "costs_as_share_of_gross_gains_pct": finite_or_none(share, 2),
            }
        )
        return out


def performance(equity: FloatArray, trade_results: Sequence[float], periods_per_year: float) -> dict[str, Any]:
    """Return, risk, and trade statistics from an account curve. Ratios are per year and assume a zero cash rate."""
    returns = np.diff(equity) / equity[:-1]
    count = len(returns)
    years = count / periods_per_year
    total = float(equity[-1] / equity[0] - 1.0)
    mean = float(np.mean(returns)) if count else 0.0
    spread = float(np.std(returns, ddof=1)) if count > 1 else 0.0
    downside = float(np.sqrt(np.mean(np.minimum(returns, 0.0) ** 2))) if count else 0.0
    active = spread > 1e-12
    annual = math.sqrt(periods_per_year)
    sharpe = mean / spread * annual if active else 0.0
    fall = drawdown(equity) if count else None
    depth = fall.depth if fall else 0.0
    growth = (1.0 + total) ** (1.0 / years) - 1.0 if years > 0 and total > -1.0 else -1.0
    results = np.asarray(trade_results, dtype=np.float64)
    wins, losses = results[results > 0], results[results <= 0]
    lost = float(-np.sum(losses))
    p_value = float(stats.ttest_1samp(returns, 0.0, alternative="greater").pvalue) if active and count > 2 else 1.0
    error = math.sqrt((1.0 + 0.5 * sharpe**2 / periods_per_year) / years) if years else None
    tail = count >= 60 and active
    return {
        "net_profit": round(float(equity[-1] - equity[0]), 2),
        "return_pct": round(100.0 * total, 3),
        # A yearly rate from a few weeks of data is meaningless, so it is left out.
        "annual_return_pct": round(100.0 * growth, 3) if years >= 0.5 else None,
        "annual_volatility_pct": round(100.0 * spread * annual, 3),
        "sharpe_ratio": round(sharpe, 3),
        "sharpe_standard_error": finite_or_none(error, 3),
        "sortino_ratio": round(mean / downside * annual, 3) if downside > 1e-12 else 0.0,
        "p_value_mean_return": round(p_value, 4),
        "max_drawdown_pct": round(100.0 * depth, 3),
        "longest_drawdown_bars": fall.longest if fall else 0,
        "calmar_ratio": finite_or_none(growth / depth if depth > 0 and years >= 0.5 else None, 3),
        "worst_bar_pct": round(100.0 * float(np.min(returns)), 3) if count else 0.0,
        "worst_20_bars_pct": round(100.0 * float(np.min(equity[20:] / equity[:-20] - 1.0)), 3) if count >= 40 else None,
        "value_at_risk_95_pct": round(100.0 * historical_var(returns), 3) if tail else None,
        "expected_shortfall_95_pct": round(100.0 * expected_shortfall(returns), 3) if tail else None,
        "total_trades": len(results),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate": round(len(wins) / len(results), 4) if len(results) else 0.0,
        "average_win": round(float(np.mean(wins)), 2) if len(wins) else 0.0,
        "average_loss": round(float(np.mean(losses)), 2) if len(losses) else 0.0,
        "expectancy": round(float(np.mean(results)), 2) if len(results) else 0.0,
        "profit_factor": finite_or_none(float(np.sum(wins)) / lost if lost > 0 else None, 3),
        "enough_trades": len(results) >= MINIMUM_TRADES,
    }  # fmt: skip


@dataclass(frozen=True)
class MarketContext:
    """Per-bar facts computed once and shared by the many runs of a parameter search."""

    daily_volume: FloatArray
    daily_volatility: FloatArray
    last_of_session: np.ndarray
    regimes: np.ndarray
    #: Nights between the bar before and this one. A weekend counts as three.
    nights: np.ndarray


def market_context(series: CandleSeries, calendar: TradingCalendar) -> MarketContext:
    """Usual daily volume and volatility before each bar, session ends, and the regime after each bar."""
    count = len(series)
    returns = np.concatenate([[np.nan], np.diff(np.log(series.closes))])
    last = np.zeros(count, dtype=bool)
    if series.timeframe.is_intraday:
        days = session_ids(series, calendar)
        last[:-1] = days[1:] != days[:-1]
        totals = np.asarray(np.bincount(days, weights=series.volumes), dtype=np.float64)
        usual = lag(np.asarray(rolling_mean(totals, min(20, len(totals))), dtype=np.float64))
        volume = usual[days]
        bars_per_day = max(1.0, count / (days[-1] + 1))
    else:
        bars_per_day = 1.0 / max(1.0, series.timeframe.seconds / 86_400 * 5 / 7)
        volume = lag(rolling_mean(series.volumes, min(20, count))) * bars_per_day
    volatility = lag(rolling_std(returns, min(20, max(2, count)))) * math.sqrt(bars_per_day)
    return MarketContext(volume, volatility, last, regime_history(series), _nights(series, calendar))


def _nights(series: CandleSeries, calendar: TradingCalendar) -> np.ndarray:
    # Daily bars carry their trading date at midnight UTC, so their date must not be moved to another time zone.
    zone = calendar.tz if series.timeframe.is_intraday else UTC
    days = np.array([c.timestamp.astimezone(zone).date().toordinal() for c in series.candles], dtype=np.int64)
    return np.concatenate([[0], np.diff(days)])


def run_backtest(
    series: CandleSeries,
    instrument: Instrument,
    template: StrategyTemplate,
    params: Mapping[str, Any] | None = None,
    config: BacktestConfig | None = None,
    *,
    first_bar: int | None = None,
    last_bar: int | None = None,
    context: MarketContext | None = None,
    capital: float | None = None,
    fewest_bars: int = 20,
) -> BacktestResult:
    """Run one strategy with one set of settings.

    ``first_bar`` is the first bar on which a trade may open. Earlier bars only warm up the indicators, so an
    out-of-sample test can start at full strength without its results including the training period.
    """
    settings = config or BacktestConfig()
    values = template.settings(params)
    start = max(template.warmup, 1) if first_bar is None else first_bar
    stop = len(series) if last_bar is None else min(last_bar, len(series))
    if stop - start < fewest_bars:
        raise InsufficientDataError(
            f"{template.name} needs {template.warmup} bars to warm up and at least {fewest_bars} more to trade; "
            f"{len(series)} are available."
        )
    visible = series.head(stop)
    signals = template.run(visible, values, instrument.calendar)
    facts = (
        context
        if context is not None and len(context.regimes) >= stop
        else market_context(visible, instrument.calendar)
    )
    desk = _Desk(visible, instrument, template, values, settings, signals, facts, start, capital)
    return desk.run()


class _Desk:
    """The state of one run."""

    def __init__(
        self, series: CandleSeries, instrument: Instrument, template: StrategyTemplate, params: Params,
        config: BacktestConfig, signals: Signals, facts: MarketContext, start: int, capital: float | None,
    ) -> None:  # fmt: skip
        self.series, self.instrument, self.template = series, instrument, template
        self.params, self.config, self.signals, self.facts, self.start = params, config, signals, facts, start
        self.cash = config.initial_capital if capital is None else capital
        self.opening = self.cash
        short = instrument.short_selling_allowed if config.allow_short is None else config.allow_short
        #: Day trades may be short even where overnight short positions are not possible.
        self.may_short = short or (config.allow_short is None and signals.flat_at_close)
        self.product = Product.INTRADAY if signals.flat_at_close else Product.DELIVERY
        self.rates = holding_rates(instrument, config.holding_rate)
        self.trades: list[Trade] = []
        self.skipped: Counter[str] = Counter()
        self.too_small_for: Counter[str] = Counter()
        self.traded_value = 0.0
        self.ambiguous = 0
        self._flat()

    def _flat(self) -> None:
        self.side = 0
        self.quantity = self.entry_price = self.entry_cost = self.planned_risk = self.entry_equity = 0.0
        self.borrowed = self.held_cost = 0.0
        self.stop: float | None = None
        self.target: float | None = None
        self.entry_bar = 0
        self.entry_regime = ""

    # One bar at a time ----------------------------------------------------------------------------------

    def run(self) -> BacktestResult:
        candles, signals = self.series.candles, self.signals
        count = len(candles)
        equity = np.empty(count - self.start + 1)
        held = np.zeros(count - self.start, dtype=bool)
        equity[0] = self.cash
        blocked = 0
        for i in range(self.start, count):
            bar = candles[i]
            wanted = int(signals.direction[i - 1])
            if wanted != blocked:
                blocked = 0
            if self.side:
                self._keep_overnight(i)
                reason = self._leaves_at_open(i, wanted)
                if reason:
                    self._close(i, bar.open, reason)
                    if reason == "time_limit":
                        blocked = wanted
            if not self.side and wanted and wanted != blocked:
                self._open(i, wanted)
            if self.side:
                held[i - self.start] = True
                fill = self._inside(bar)
                if fill is not None:
                    blocked = self.side
                    self._close(i, fill.price, fill.reason, self.target if "take_profit" in fill.reason else None)
                elif signals.flat_at_close and self.facts.last_of_session[i]:
                    self._close(i, bar.close, "session_end")
            if self.side and i == count - 1:
                self._close(i, bar.close, "end_of_data")
            equity[i - self.start + 1] = self.cash + self._open_profit(bar.close)
            if equity[i - self.start + 1] <= 0:
                equity[i - self.start + 1 :] = 1e-9
                self.skipped["account_wiped_out"] += 1
                break
        return BacktestResult(
            self.series.symbol, self.template.id, dict(self.params), self.config, tuple(self.trades), equity, held,
            self.traded_value, self.start, count, self.instrument.calendar.periods_per_year(self.series.timeframe),
            dict(self.skipped), self.ambiguous, self.series.closes[self.start - 1 :],
            self.facts.regimes[self.start : count], dict(self.too_small_for),
        )  # fmt: skip

    def _keep_overnight(self, i: int) -> None:
        """Pay for the nights since the bar before: interest on a loan, a borrowing fee, or a currency's financing."""
        nights = int(self.facts.nights[i])
        if nights <= 0:
            return
        value = self.quantity * self.instrument.contract_size * self.series.candles[i - 1].close
        side = OrderSide.BUY if self.side > 0 else OrderSide.SELL
        yearly = self.rates.on(side, value=value, borrowed=self.borrowed)
        cost = yearly * nights / 365.0 * self.config.cost_multiple
        self.cash -= cost
        self.held_cost += cost

    def _leaves_at_open(self, i: int, wanted: int) -> str | None:
        if wanted == -self.side:
            return "reversal"
        if wanted == 0 and self.signals.exit_on_flat:
            return "signal"
        if self.signals.max_bars is not None and i - self.entry_bar >= self.signals.max_bars:
            return "time_limit"
        return None

    def _inside(self, bar: Any) -> BarFill | None:
        side = OrderSide.BUY if self.side > 0 else OrderSide.SELL
        if self.stop is not None and self.target is not None:
            low, high = min(self.stop, self.target), max(self.stop, self.target)
            self.ambiguous += bar.low <= low and bar.high >= high
        return exit_on_bar(side, bar, self.stop, self.target)

    # Orders ---------------------------------------------------------------------------------------------

    def _fill_price(self, i: int, price: float, direction: int, quantity: float) -> float:
        """The open or trigger price made worse by half the spread, slippage, and impact."""
        spread = self.config.spread if self.config.spread is not None else assumed_spread(self.instrument, price)
        volume, volatility = float(self.facts.daily_volume[i]), float(self.facts.daily_volatility[i])
        known = self.series.has_volume and math.isfinite(volume) and volume > 0 and math.isfinite(volatility)
        slip = estimate_slippage(
            price, spread, quantity,
            average_daily_quantity=volume if known else None, daily_volatility=volatility if known else None,
            impact_coefficient=self.config.impact_coefficient,
        )  # fmt: skip
        return max(price + direction * (spread / 2.0 + slip.total) * self.config.cost_multiple, 1e-9)

    def _charges(self, side: OrderSide, quantity: float, price: float) -> float:
        if self.config.fixed_commission is not None:
            base = self.config.fixed_commission * quantity
        else:
            cost = trading_costs(self.instrument, side, quantity, price, product=self.product)
            base = cost_in_quote_currency(self.instrument, cost, quantity, price)
        return (base + self.config.extra_commission * quantity) * self.config.cost_multiple

    def _open(self, i: int, side: int) -> None:
        if side < 0 and not self.may_short:
            self.skipped["short_not_allowed"] += 1
            return
        regime = str(self.facts.regimes[i - 1])
        if (
            self.config.regime_filter
            and self.template.regimes
            and regime not in {r.value for r in self.template.regimes}
        ):
            self.skipped["unsuitable_regime"] += 1
            return
        distance = float(self.signals.stop_distance[i - 1])
        if not (math.isfinite(distance) and distance > 0):
            self.skipped["no_stop"] += 1
            return
        price, size = self.series.candles[i].open, self.instrument.contract_size
        by_risk = self.cash * self.config.risk_per_trade / (distance * size)
        by_money = self.cash * self.config.max_leverage / (price * size)
        volume = float(self.facts.daily_volume[i])
        known = self.series.has_volume and math.isfinite(volume) and volume > 0
        by_volume = self.config.participation_limit * volume if known else math.inf
        quantity = min(by_risk, by_money, by_volume, self.instrument.max_quantity)
        quantity = round_down(quantity, self.instrument.lot_step)
        if quantity < self.instrument.min_quantity:
            self.skipped["too_small"] += 1
            # What cannot be bought at all is said first: allowing a larger risk would not help there.
            least = self.instrument.min_quantity
            self.too_small_for["money" if by_money < least else "volume" if by_volume < least else "risk"] += 1
            return
        fill = self._fill_price(i, price, side, quantity)
        # The fill is above the open, so a full-size order may no longer fit in the account.
        while quantity * size * fill > self.cash * self.config.max_leverage and quantity > self.instrument.min_quantity:
            quantity = round_down(
                min(quantity - self.instrument.lot_step, self.cash * self.config.max_leverage / (fill * size)),
                self.instrument.lot_step,
            )
        if quantity < self.instrument.min_quantity:
            self.skipped["too_small"] += 1
            self.too_small_for["money"] += 1
            return
        self.entry_equity = self.cash
        self.side, self.quantity, self.entry_price, self.entry_bar = side, quantity, fill, i
        self.stop = max(fill - side * distance, 1e-9)
        reach = float(self.signals.target_distance[i - 1]) if self.signals.target_distance is not None else math.nan
        self.target = max(fill + side * reach, 1e-9) if math.isfinite(reach) and reach > 0 else None
        self.borrowed = max(0.0, quantity * size * fill - self.cash)
        self.entry_cost = self._charges(OrderSide.BUY if side > 0 else OrderSide.SELL, quantity, fill)
        self.cash -= self.entry_cost
        self.planned_risk = distance * quantity * size
        self.entry_regime = regime
        self.traded_value += quantity * size * fill

    def _close(self, i: int, price: float, reason: str, limit: float | None = None) -> None:
        fill = self._fill_price(i, price, -self.side, self.quantity)
        if limit is not None:
            # A target is a limit order: it can miss, but it cannot fill at a worse price.
            fill = max(fill, limit) if self.side > 0 else min(fill, limit)
        gross = (fill - self.entry_price) * self.side * self.quantity * self.instrument.contract_size
        cost = self._charges(OrderSide.SELL if self.side > 0 else OrderSide.BUY, self.quantity, fill)
        self.cash += gross - cost
        self.traded_value += self.quantity * self.instrument.contract_size * fill
        candles = self.series.candles
        self.trades.append(
            Trade(
                self.side, self.quantity, self.entry_bar, i, candles[self.entry_bar].timestamp, candles[i].timestamp,
                self.entry_price, fill, gross, self.entry_cost + self.held_cost + cost, self.planned_risk, reason,
                self.entry_regime, self.entry_equity, self.held_cost,
            )
        )  # fmt: skip
        self._flat()

    def _open_profit(self, price: float) -> float:
        return (price - self.entry_price) * self.side * self.quantity * self.instrument.contract_size


def buy_and_hold(result: BacktestResult, instrument: Instrument, config: BacktestConfig) -> dict[str, Any]:
    """Buying once at the start and selling at the end, over the same bars and with the same charges."""
    closes = result.closes
    price = float(closes[0])
    spread = config.spread if config.spread is not None else assumed_spread(instrument, price)
    entry = price + spread / 2.0
    quantity = config.initial_capital / (entry * instrument.contract_size)
    cost = sum(
        cost_in_quote_currency(instrument, trading_costs(instrument, side, quantity, level), quantity, level)
        for side, level in ((OrderSide.BUY, entry), (OrderSide.SELL, float(closes[-1])))
    )
    equity = config.initial_capital + (closes - entry) * quantity * instrument.contract_size
    equity[0] = config.initial_capital
    equity[-1] -= cost
    return performance(np.maximum(equity, 1e-9), [float(equity[-1] - equity[0])], result.periods_per_year)


def by_regime(result: BacktestResult) -> dict[str, dict[str, Any]]:
    """Trades grouped by the market regime when they were opened."""
    groups: dict[str, list[Trade]] = {}
    for trade in result.trades:
        groups.setdefault(trade.regime, []).append(trade)
    bars = Counter(str(r) for r in result.regimes)
    out = {}
    for name in sorted(set(groups) | set(bars)):
        trades = groups.get(name, [])
        out[name] = {
            "bars": bars.get(name, 0),
            "trades": len(trades),
            "net_profit": round(sum(t.net for t in trades), 2),
            "win_rate": round(sum(t.net > 0 for t in trades) / len(trades), 4) if trades else None,
            "average_r": round(float(np.mean([t.r_multiple for t in trades])), 4) if trades else None,
        }
    return out
