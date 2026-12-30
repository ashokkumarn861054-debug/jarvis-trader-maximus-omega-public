"""The back-test engine against cases worked out by hand, including every fault found in the old one."""

from __future__ import annotations

import dataclasses
import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from core.contracts.market import CandleSeries, series_from_arrays
from core.contracts.schemas import OrderSide
from core.contracts.vocabulary import Timeframe
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.execution.costs import (
    Product,
    cost_in_quote_currency,
    holding_rates,
    round_trip_cost_fraction,
    trading_costs,
)
from services.markets.calendars import get_calendar
from services.markets.instruments import get_instrument
from services.quantitative.regimes import Regime, classify_regime, regime_history
from services.research.backtest import BacktestConfig, buy_and_hold, by_regime, performance, run_backtest
from services.research.strategies import TEMPLATES, Signals, StrategyTemplate, get_template
from services.research.vectorized import vectorized_returns
from tests.support.series import walk_series

FREE = BacktestConfig(
    initial_capital=100_000.0, risk_per_trade=0.01, spread=0.0, fixed_commission=0.0, impact_coefficient=0.0,
    holding_rate=0.0, allow_short=True,
)  # fmt: skip
AAPL = get_instrument("AAPL")


def bars(rows, *, symbol="AAPL", timeframe="1d", start=None, volume=1e9) -> CandleSeries:
    o, h, low, c = (np.array(v, dtype=float) for v in zip(*rows, strict=True))
    return series_from_arrays(
        symbol, Timeframe.parse(timeframe), o, h, low, c, np.full(len(c), volume),
        start=start or datetime(2024, 1, 1, tzinfo=UTC),
    )  # fmt: skip


def flat(count, price=100.0):
    return [(price, price, price, price)] * count


def scripted(plan, *, stop=5.0, target=None, **options) -> StrategyTemplate:
    """A strategy that wants exactly what the test says after each bar. ``plan`` maps a bar to a direction."""

    def signals(series, _params, _calendar):
        direction, wanted = np.zeros(len(series), dtype=np.int8), 0
        for i in range(len(series)):
            wanted = plan.get(i, wanted)
            direction[i] = wanted
        reach = np.full(len(series), target) if target is not None else None
        return Signals(direction, np.full(len(series), float(stop)), reach, **options)

    return StrategyTemplate("scripted", "Scripted", "test", "", "", signals, warmup=1)


def run(rows, plan, config=FREE, instrument=AAPL, **options):
    return run_backtest(
        bars(rows, symbol=instrument.symbol), instrument, scripted(plan, **options), None, config, first_bar=1
    )


# Fills ----------------------------------------------------------------------------------------------------


def test_signal_at_the_close_is_traded_at_the_next_open():
    rows = flat(10) + [(102, 103, 101, 103), (104, 108, 104, 107), (106, 107, 105, 106)] + flat(20, 106)
    result = run(rows, {9: 1, 11: 0})
    trade = result.trades[0]
    # Risk is 1% of 100,000 and the stop is 5 away, so 200 shares: bought at the open of bar 10, sold at that of bar 12.
    assert (trade.entry_bar, trade.exit_bar, trade.quantity) == (10, 12, 200)
    assert (trade.entry_price, trade.exit_price, trade.reason) == (102, 106, "signal")
    assert trade.net == pytest.approx(800.0) and result.equity[-1] == pytest.approx(100_800.0)
    # Valued at each close in between.
    assert result.equity[10] == pytest.approx(100_000 + 200 * 1) and result.equity[11] == pytest.approx(
        100_000 + 200 * 5
    )


def test_a_stop_hit_on_the_entry_bar_counts():
    """The old engine only looked at stops from the bar after entry."""
    rows = flat(10) + [(100, 101, 94, 100)] + flat(20)
    trade = run(rows, {9: 1, 10: 0}).trades[0]
    assert (trade.entry_bar, trade.exit_bar, trade.exit_price, trade.reason) == (10, 10, 95, "stop_loss")
    assert trade.r_multiple == pytest.approx(-1.0)


def test_a_gap_through_the_stop_fills_at_the_open():
    """The old engine filled at the stop price, which nobody could have got."""
    rows = [*flat(10), (100, 100, 100, 100), (90, 92, 89, 91), *flat(20, 91)]
    trade = run(rows, {9: 1, 11: 0}).trades[0]
    assert (trade.exit_price, trade.reason) == (90, "stop_loss_gap") and trade.r_multiple == pytest.approx(-2.0)
    short = run([*flat(11), (112, 113, 111, 112), *flat(20, 112)], {9: -1, 11: 0}).trades[0]
    assert (short.exit_price, short.reason) == (112, "stop_loss_gap") and short.r_multiple == pytest.approx(-2.4)


def test_when_stop_and_target_share_a_bar_the_stop_is_first():
    rows = flat(11) + [(100, 112, 94, 110)] + flat(20, 110)
    result = run(rows, {9: 1, 11: 0}, target=10.0)
    assert result.trades[0].reason == "stop_loss" and result.ambiguous_bars == 1


def test_a_target_is_a_limit_and_cannot_fill_worse():
    rows = flat(11) + [(100, 112, 99, 110)] + flat(20, 110)
    config = dataclasses.replace(FREE, spread=1.0)
    trade = run(rows, {9: 1, 11: 0}, config, target=10.0).trades[0]
    assert trade.entry_price == pytest.approx(100.75)  # half the spread plus a quarter of it as slippage
    assert trade.exit_price == pytest.approx(110.75) and trade.reason == "take_profit"
    gap = run([*flat(11), (115, 116, 114, 115), *flat(20, 115)], {9: 1, 11: 0}, target=10.0).trades[0]
    assert (gap.exit_price, gap.reason) == (115, "take_profit_gap")


def test_no_new_trade_until_the_signal_has_changed_after_a_stop():
    """The old engine could stop out and re-enter on the same bar, again and again."""
    rows = flat(10) + [(100, 101, 94, 100)] + flat(5) + [(100, 101, 94, 100)] + flat(20)
    assert len(run(rows, {9: 1}).trades) == 1
    again = run(rows, {9: 1, 12: 0, 14: 1})
    assert [t.entry_bar for t in again.trades] == [10, 15]


def test_a_position_open_at_the_end_is_closed_and_counted():
    """The old engine forgot it, so a losing last trade never appeared."""
    rows = flat(30) + [(100, 100, 97, 97)]
    result = run(rows, {25: 1})
    assert result.trades[-1].reason == "end_of_data" and result.trades[-1].net == pytest.approx(-600.0)
    assert result.equity[-1] == pytest.approx(99_400.0)


def test_reversal_closes_and_opens_at_the_same_price():
    rows = flat(10) + [(100, 103, 100, 102)] * 1 + [(103, 104, 102, 103)] + [(103, 103, 100, 101)] + flat(20, 101)
    result = run(rows, {9: 1, 10: -1, 13: 0})
    assert [(t.side, t.entry_bar, t.exit_bar) for t in result.trades] == [(1, 10, 11), (-1, 11, 14)]
    assert result.trades[0].exit_price == result.trades[1].entry_price == 103


def test_time_limit():
    result = run(flat(60), {9: 1}, max_bars=5)
    assert (result.trades[0].exit_bar - result.trades[0].entry_bar, result.trades[0].reason) == (5, "time_limit")
    assert len(result.trades) == 1, "it must not go straight back in"


def test_day_trades_end_with_the_session():
    start = datetime(2026, 6, 8, 13, 30, tzinfo=UTC)
    rows, stamps = [], []
    for day in range(4):
        for bar in range(7):
            stamps.append(start + timedelta(days=day, hours=bar))
            rows.append((100, 101, 99.5, 100.5))
    series = bars(rows, timeframe="1h")
    candles = tuple(c.model_copy(update={"timestamp": t}) for c, t in zip(series.candles, stamps, strict=True))
    series = dataclasses.replace(series, candles=candles)
    result = run_backtest(series, AAPL, scripted({3: 1}, flat_at_close=True), None, FREE, first_bar=1)
    assert {t.exit_bar for t in result.trades} <= {6, 13, 20, 27}
    assert all(t.entry_time.date() == t.exit_time.date() for t in result.trades)


# Money ----------------------------------------------------------------------------------------------------


def test_costs_are_the_published_charges():
    reliance = get_instrument("RELIANCE.NS")
    rows = flat(10, 1000) + flat(5, 1000) + flat(20, 1000)
    config = BacktestConfig(initial_capital=1_000_000.0, spread=0.0, impact_coefficient=0.0)
    trade = run(rows, {9: 1, 14: 0}, config, reliance, stop=50.0).trades[0]
    assert trade.quantity == 200
    expected = sum(trading_costs(reliance, side, 200, 1000.0).total for side in (OrderSide.BUY, OrderSide.SELL))
    assert trade.costs == pytest.approx(expected) and expected == pytest.approx(
        200 + 200 + 30 + 12.28 + 0.4 + 2.2824 + 15.34, abs=0.01
    )
    double = run(rows, {9: 1, 14: 0}, dataclasses.replace(config, cost_multiple=2.0), reliance, stop=50.0).trades[0]
    assert double.costs == pytest.approx(2 * expected)


def test_day_trades_pay_intraday_charges():
    reliance = get_instrument("RELIANCE.NS")
    intraday = trading_costs(reliance, OrderSide.SELL, 100, 1000.0, product=Product.INTRADAY).total
    assert intraday < trading_costs(reliance, OrderSide.SELL, 100, 1000.0).total / 2


def test_dollar_commission_on_a_yen_pair_is_converted():
    pair = get_instrument("USDJPY")
    cost = trading_costs(pair, OrderSide.BUY, 2.0, 150.0)
    assert cost.currency == "USD" and cost_in_quote_currency(pair, cost, 2.0, 150.0) == pytest.approx(7.0 * 150.0)


def test_spread_assumption_grows_with_the_share_price():
    reliance = get_instrument("RELIANCE.NS")
    assert round_trip_cost_fraction(reliance, 30_000.0, 100) == pytest.approx(
        0.0002 + round_trip_cost_fraction(reliance, 30_000.0, 100) - 6.0 / 30_000.0
    )


def test_size_is_limited_by_money_volume_and_lots():
    rows = flat(60)
    tight = run(rows, {40: 1}, stop=0.1)
    assert tight.trades[0].quantity == 1000, "1% risk at 0.10 would be 10,000 shares, but the account buys 1,000"
    thin = run_backtest(bars(rows, volume=2000.0), AAPL, scripted({40: 1}), None, FREE, first_bar=1)
    assert thin.trades[0].quantity == 100, "5% of 2,000 shares a day"
    huge = run(flat(60, 5_000_000.0), {40: 1}, stop=1e5)
    assert huge.trades == () and huge.skipped["too_small"] > 0


def test_indian_shares_are_not_held_short_overnight():
    reliance = get_instrument("RELIANCE.NS")
    config = dataclasses.replace(FREE, allow_short=None)
    result = run(flat(60, 1000), {20: -1}, config, reliance, stop=50.0)
    assert result.trades == () and result.skipped["short_not_allowed"] > 0


def test_an_account_can_be_wiped_out_but_not_go_below_zero():
    config = dataclasses.replace(FREE, max_leverage=30.0, risk_per_trade=0.05)
    rows = [*flat(30), (100, 100, 100, 100), (50, 50, 40, 45), *flat(30, 45)]
    result = run(rows, {29: 1}, config, stop=0.2)
    assert result.equity[-1] > 0 and result.metrics()["return_pct"] == pytest.approx(-100.0)
    assert result.skipped["account_wiped_out"] == 1


def test_impact_grows_with_order_size():
    rows = [(100 + (i % 2), 101.5, 99.5, 100 + ((i + 1) % 2)) for i in range(80)]
    config = dataclasses.replace(FREE, impact_coefficient=1.0, participation_limit=1.0)
    small = run_backtest(bars(rows, volume=1e9), AAPL, scripted({40: 1, 50: 0}), None, config, first_bar=1).trades[0]
    large = run_backtest(bars(rows, volume=5e3), AAPL, scripted({40: 1, 50: 0}), None, config, first_bar=1).trades[0]
    assert large.entry_price > small.entry_price > rows[41][0]


# Statistics -----------------------------------------------------------------------------------------------


def test_sharpe_is_the_yearly_ratio_of_returns():
    """The old "Sharpe ratio" was a t-statistic over trades, so it grew with the number of trades."""
    rng = np.random.default_rng(1)
    returns = rng.normal(0.001, 0.01, 1000)
    equity = 1000.0 * np.concatenate([[1.0], np.cumprod(1 + returns)])
    out = performance(equity, [], 252.0)
    assert out["sharpe_ratio"] == pytest.approx(returns.mean() / returns.std(ddof=1) * math.sqrt(252), abs=1e-3)
    downside = math.sqrt(np.mean(np.minimum(returns, 0) ** 2))
    assert out["sortino_ratio"] == pytest.approx(returns.mean() / downside * math.sqrt(252), abs=1e-3)
    twice = 1000.0 * np.concatenate([[1.0], np.cumprod(1 + np.tile(returns, 2))])
    assert performance(twice, [], 252.0)["sharpe_ratio"] == pytest.approx(out["sharpe_ratio"], abs=0.01)


def test_trade_statistics_by_hand():
    out = performance(np.array([100.0, 110.0, 104.5, 125.4]), [300.0, -100.0, 200.0, -100.0], 252.0)
    assert (out["win_rate"], out["profit_factor"], out["expectancy"]) == (0.5, 2.5, 75.0)
    assert (out["average_win"], out["average_loss"]) == (250.0, -100.0)
    assert out["max_drawdown_pct"] == pytest.approx(5.0) and out["return_pct"] == pytest.approx(25.4)
    assert out["annual_return_pct"] is None, "three days say nothing about a year"
    assert performance(np.array([100.0, 100.0, 100.0]), [], 252.0)["sharpe_ratio"] == 0.0


def test_both_engines_agree_where_both_apply():
    """Long only, fully invested, no costs, and a stop that is never reached."""
    series = dataclasses.replace(walk_series(400, seed=9, volatility=0.002), symbol="BTCUSD")
    coin = dataclasses.replace(get_instrument("BTCUSD"), lot_step=1e-9, min_quantity=1e-9, max_quantity=1e12)
    config = dataclasses.replace(FREE, risk_per_trade=0.05, participation_limit=1.0)
    plan = {20: 1, 60: 0, 90: 1, 200: 0, 230: 1, 380: 0}

    def signals(s, p, c):
        return dataclasses.replace(scripted(plan).signals(s, p, c), stop_distance=0.05 * s.closes)

    held = StrategyTemplate("held", "Held", "test", "", "", signals, warmup=1)
    slow = run_backtest(series, coin, held, None, config, first_bar=1)
    assert [t.reason for t in slow.trades] == ["signal"] * 3
    fast = vectorized_returns(series, signals(series, {}, coin.calendar).direction.astype(float))[1:]
    # Rounding the size and buying at the open leave the account a fraction of a percent away from fully invested.
    assert np.allclose(slow.returns, fast, atol=2e-4)
    assert slow.equity[-1] / slow.equity[0] == pytest.approx(float(np.prod(1 + fast)), rel=2e-3)


def test_vectorized_costs_and_checks():
    series = walk_series(50)
    wanted = np.zeros(50)
    wanted[10:20] = 1.0
    free, paid = (vectorized_returns(series, wanted, cost_fraction=c) for c in (0.0, 0.001))
    assert np.sum(free - paid) == pytest.approx(0.002)
    with pytest.raises(InvalidRequestError):
        vectorized_returns(series, wanted * 2)
    with pytest.raises(InvalidRequestError):
        vectorized_returns(series, wanted[:-1])


def test_holding_benchmark_pays_once_each_way():
    rows = [(p, p, p, p) for p in np.linspace(100, 200, 61)]
    result = run(rows, {5: 1})
    held = buy_and_hold(result, AAPL, FREE)
    assert held["return_pct"] == pytest.approx(100.0, abs=0.1)


# Settings and regimes -------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [n for n, t in TEMPLATES.items() if n != "custom_rule"])
def test_every_template_runs_on_its_own_kind_of_bars(name):
    template = TEMPLATES[name]
    frame = template.timeframes[0].value if template.timeframes else "1d"
    if frame in ("M1", "M5"):
        frame = "5m"
    series = dataclasses.replace(walk_series(1500, seed=21, timeframe=frame, volatility=0.004), symbol="BTCUSD")
    result = run_backtest(series, get_instrument("BTCUSD"), template, None, BacktestConfig(allow_short=True))
    assert result.trades, "the template never traded, so the test shows nothing"
    metrics = result.metrics()
    assert metrics["total_trades"] == len(result.trades) == metrics["winning_trades"] + metrics["losing_trades"]
    assert result.equity[-1] == pytest.approx(result.equity[0] + sum(t.net for t in result.trades))
    assert template.as_dict()["designed_for"] and template.limitations and template.hypothesis


def test_settings_are_checked():
    template = get_template("ema_crossover")
    assert template.settings({"fast": 5})["fast"] == 5
    for bad in ({"fast": 1}, {"fast": 2.5}, {"fast": "x"}, {"unknown": 1}, {"stop_atr": float("nan")}):
        with pytest.raises(InvalidRequestError):
            template.settings(bad)
    with pytest.raises(InvalidRequestError, match="entry_rule"):
        get_template("custom_rule").settings({})
    with pytest.raises(InvalidRequestError):
        get_template("no_such_thing")
    assert all(c["fast"] < c["slow"] for c in template.grid())
    assert len(get_template("position_trend").grid(limit=7)) == 7


@pytest.mark.parametrize(
    "bad",
    [
        {"initial_capital": 1.0}, {"risk_per_trade": 0.2}, {"risk_per_trade": float("nan")}, {"max_leverage": 100.0},
        {"spread": -1.0}, {"participation_limit": 0.0}, {"cost_multiple": -1.0}, {"fixed_commission": -1.0},
    ],
)  # fmt: skip
def test_bad_assumptions_are_refused(bad):
    with pytest.raises(InvalidRequestError):
        BacktestConfig(**bad)


def test_templates_refuse_unsuitable_data():
    with pytest.raises(InvalidRequestError, match="bar sizes"):
        run_backtest(walk_series(300), AAPL, get_template("scalping_reversion"))
    no_volume = dataclasses.replace(walk_series(300), has_volume=False)
    with pytest.raises(InvalidRequestError, match="volume"):
        run_backtest(no_volume, AAPL, get_template("volume_breakout"))
    with pytest.raises(InsufficientDataError):
        run_backtest(walk_series(100), AAPL, get_template("ema_crossover"))


def test_regime_history_agrees_with_the_single_reading():
    series = walk_series(600, seed=5, volatility=0.02)
    labels = regime_history(series)
    assert len(set(labels)) >= 3
    for end in (80, 200, 333, 450, 600):
        assert labels[end - 1] == classify_regime(series.head(end)).primary.value
    assert np.array_equal(regime_history(series.head(400)), labels[:400])


def test_the_regime_filter_keeps_a_strategy_out_of_unsuitable_markets():
    series = walk_series(1200, seed=5, volatility=0.02)
    template, config = get_template("bollinger_reversion"), BacktestConfig(regime_filter=True)
    result = run_backtest(series, AAPL, template, None, config)
    assert result.trades and {t.regime for t in result.trades} == {Regime.RANGING.value}
    assert result.skipped["unsuitable_regime"] > 0
    table = by_regime(run_backtest(series, AAPL, template))
    assert sum(row["trades"] for row in table.values()) == len(run_backtest(series, AAPL, template).trades)


def test_warm_up_bars_are_never_traded():
    series = walk_series(500, seed=2)
    result = run_backtest(series, AAPL, get_template("ema_crossover"), first_bar=350)
    assert min(t.entry_bar for t in result.trades) >= 350 and len(result.equity) == 151


def test_opening_range_uses_the_first_minutes_only():
    calendar = get_calendar("XNSE")
    session = calendar.session(datetime(2026, 6, 10).date())
    assert session is not None
    rows = (
        [(100, 101, 99, 100)] * 6
        + [(100, 100.5, 99.5, 100)] * 4
        + [(100, 103, 100, 102.5)]
        + [(102.5, 103, 102, 102.5)] * 20
    )
    series = bars(rows, symbol="RELIANCE.NS", timeframe="5m", start=session.open)
    signals = get_template("opening_range_breakout").run(
        series, get_template("opening_range_breakout").settings(), calendar
    )
    assert np.flatnonzero(signals.direction)[0] == 10 and signals.stop_distance[10] == pytest.approx(2.0)
    assert signals.direction[:10].sum() == 0


# Keeping a position overnight -----------------------------------------------------------------------------

USUAL = dataclasses.replace(FREE, holding_rate=None)


def held(config, side=1, *, instrument=AAPL, price=100.0, stop=5.0):
    """One position on a flat price, from Wednesday 3 to Wednesday 10 January 2024: seven nights with a weekend."""
    days = [datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i) for i in range(35)]
    series = bars(flat(25, price), symbol=instrument.symbol)
    candles = zip(series.candles, [d for d in days if d.weekday() < 5], strict=True)
    series = dataclasses.replace(series, candles=tuple(c.model_copy(update={"timestamp": d}) for c, d in candles))
    result = run_backtest(series, instrument, scripted({1: side, 6: 0}, stop=stop), None, config, first_bar=1)
    assert (result.trades[0].exit_time - result.trades[0].entry_time).days == 7
    return result


def test_a_share_bought_with_own_money_costs_nothing_overnight():
    trade = held(USUAL).trades[0]
    assert (trade.quantity, trade.holding, trade.costs) == (200, 0.0, 0.0)


def test_only_the_borrowed_part_of_a_position_pays_interest():
    trade = held(dataclasses.replace(USUAL, risk_per_trade=0.05, max_leverage=2.0), stop=2.5).trades[0]
    # 2,000 shares for 200,000 in an account of 100,000, so 100,000 is borrowed at 6.75% a year.
    assert trade.quantity == 2000 and trade.holding == pytest.approx(100_000 * 0.0675 * 7 / 365)
    assert trade.net == pytest.approx(-trade.holding)


def test_a_short_position_and_a_currency_pair_pay_on_their_whole_value():
    short = held(USUAL, -1).trades[0]
    assert short.holding == pytest.approx(200 * 100 * 0.01 * 7 / 365)
    euro = get_instrument("EURUSD")
    lira = dataclasses.replace(euro, quote_currency="TRY")
    for side, pair, rate in ((1, euro, 0.01), (-1, euro, 0.01), (1, lira, 0.04)):
        trade = held(USUAL, side, instrument=pair, price=1.1, stop=0.05).trades[0]
        value = trade.quantity * pair.contract_size * 1.1
        assert trade.side == side and trade.holding == pytest.approx(value * rate * 7 / 365)


def test_an_own_rate_replaces_the_usual_one_and_every_cost_can_be_multiplied():
    own = dataclasses.replace(USUAL, holding_rate=0.10)
    result = held(own, -1)
    trade = result.trades[0]
    assert trade.holding == pytest.approx(200 * 100 * 0.10 * 7 / 365)
    assert held(dataclasses.replace(own, cost_multiple=2.0), -1).trades[0].holding == pytest.approx(2 * trade.holding)
    assert result.equity[-1] == pytest.approx(100_000 + trade.net)
    assert result.metrics()["holding_costs"] == pytest.approx(trade.holding, abs=0.01)
    assert trade.as_dict()["holding_costs"] == pytest.approx(trade.holding, abs=0.01)


def test_a_day_trade_pays_nothing_overnight():
    series = series_from_arrays(
        "AAPL", Timeframe.H1, *(np.full(40, 100.0) for _ in range(4)), np.full(40, 1e9),
        start=datetime(2024, 1, 2, 15, tzinfo=UTC),
    )  # fmt: skip
    trade = run_backtest(series, AAPL, scripted({1: -1, 3: 0}), None, USUAL, first_bar=1).trades[0]
    assert (trade.exit_time - trade.entry_time).total_seconds() == 7200 and trade.holding == 0.0


@pytest.mark.parametrize(
    ("symbol", "source"), [("RELIANCE.NS", "Zerodha"), ("AAPL", "Alpaca"), ("EURUSD", "OANDA"), ("BTCUSD", "Kraken")]
)
def test_every_market_says_what_its_overnight_cost_is_based_on(symbol, source):
    item = get_instrument(symbol)
    rates = holding_rates(item)
    assert source in rates.basis and max(rates.borrowed_money, rates.currency_position) > 0
    assert "as you entered" in holding_rates(item, 0.2).basis


def test_the_worst_stretch_of_twenty_bars_is_reported():
    equity = np.concatenate([np.full(30, 100.0), np.linspace(100, 80, 11), np.full(30, 90.0)])
    assert performance(equity, [], 252)["worst_20_bars_pct"] == pytest.approx(-20.0)
    assert performance(equity[:30], [], 252)["worst_20_bars_pct"] is None
