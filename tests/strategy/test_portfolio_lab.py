"""Portfolios and pairs: money is conserved, the past alone decides, and unrelated prices earn nothing."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from core.contracts.market import CandleSeries
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.markets.instruments import get_instrument
from services.research.portfolio_lab import align, backtest_pair, backtest_portfolio
from tests.support.series import from_closes, random_walk, walk_series

NAMES = ("AAPL", "MSFT", "NVDA", "IBM")


def named(series: CandleSeries, symbol: str) -> CandleSeries:
    return dataclasses.replace(series, symbol=symbol)


def group(count=700, *, seed=1, **options):
    series = {n: named(walk_series(count, seed=seed + i, **options), n) for i, n in enumerate(NAMES)}
    return series, {n: get_instrument(n) for n in NAMES}


def test_only_shared_bars_are_used_and_nothing_is_filled():
    a, b = walk_series(200, seed=1), walk_series(200, seed=2)
    missing = dataclasses.replace(b, candles=b.candles[:50] + b.candles[60:])
    panel = align({"A": a, "B": missing})
    assert len(panel.stamps) == 190 and panel.dropped == {"A": 10, "B": 0}
    assert panel.closes[50, 0] == a.closes[60] and panel.closes[50, 1] == b.closes[60]
    with pytest.raises(InvalidRequestError):
        align({"A": a})
    with pytest.raises(InsufficientDataError):
        align({"A": a.head(100), "B": dataclasses.replace(b, candles=b.candles[90:])})


@pytest.mark.parametrize(
    "method", ["equal_weight", "inverse_volatility", "minimum_variance", "risk_parity", "hierarchical"]
)
def test_every_method_holds_a_full_portfolio_and_pays_for_changes(method):
    series, items = group()
    result = backtest_portfolio(series, items, method=method)
    assert len(result.weights) > 20 and result.total_costs > 0 and result.yearly_turnover > 0
    for row in result.weights:
        weights = [row[n] for n in NAMES]
        assert sum(weights) == pytest.approx(1.0, abs=0.001) and min(weights) >= 0
    assert result.metrics["max_drawdown_pct"] > 0


def test_with_prices_that_stand_still_only_the_costs_are_lost():
    rng = np.random.default_rng(1)
    flat = {
        n: named(from_closes(100.0 + i + rng.normal(0, 1e-7, 400), volumes=np.full(400, 1e6), spread=0.0), n)
        for i, n in enumerate(NAMES)
    }
    result = backtest_portfolio(flat, {n: get_instrument(n) for n in NAMES}, method="equal_weight")
    assert result.equity[0] - result.equity[-1] == pytest.approx(result.total_costs, rel=1e-3)


def test_the_future_does_not_change_past_weights():
    series, items = group(seed=7)
    whole = backtest_portfolio(series, items, method="risk_parity")
    part = backtest_portfolio({n: s.head(500) for n, s in series.items()}, items, method="risk_parity")
    assert whole.weights[: len(part.weights)] == part.weights
    assert np.allclose(whole.equity[: len(part.equity)], part.equity)


def test_rotation_holds_what_rose_and_cash_when_nothing_did():
    rising = named(from_closes(100 * 1.002 ** np.arange(500), volumes=np.full(500, 1e6)), "AAPL")
    falling = named(from_closes(100 * 0.998 ** np.arange(500), volumes=np.full(500, 1e6)), "MSFT")
    items = {n: get_instrument(n) for n in ("AAPL", "MSFT")}
    result = backtest_portfolio({"AAPL": rising, "MSFT": falling}, items, method="momentum_rotation", hold=1)
    assert all(row["AAPL"] == 1.0 and row["MSFT"] == 0.0 for row in result.weights)
    assert result.metrics["return_pct"] > result.benchmark["return_pct"] > 0
    both = {"AAPL": falling, "MSFT": falling}
    idle = backtest_portfolio(both, items, method="momentum_rotation", hold=1)
    assert idle.equity[-1] == idle.equity[0] == 1_000_000.0


def test_different_currencies_are_not_added_together():
    series = {"AAPL": walk_series(300), "RELIANCE.NS": walk_series(300, seed=2)}
    with pytest.raises(InvalidRequestError, match="one currency"):
        backtest_portfolio(series, {n: get_instrument(n) for n in series})
    ok, items = group(300)
    for bad in ({"method": "magic"}, {"rebalance_every": 0}, {"lookback": 5}):
        with pytest.raises(InvalidRequestError):
            backtest_portfolio(ok, items, **bad)


# Pairs ----------------------------------------------------------------------------------------------------


def related(count=1200, *, seed=5, ratio=0.8):
    """Two prices tied together by a spread that keeps returning."""
    rng = np.random.default_rng(seed)
    b = np.log(random_walk(count, seed=seed, volatility=0.01))
    gap = np.zeros(count)
    for i in range(1, count):
        gap[i] = 0.8 * gap[i - 1] + rng.normal(0, 0.008)
    a = 0.9 + ratio * b + gap
    volumes = np.full(count, 1e7)
    return (
        named(from_closes(np.exp(a), volumes=volumes, spread=0.0005), "AAPL"),
        named(from_closes(np.exp(b), volumes=volumes, spread=0.0005), "MSFT"),
    )


PAIR = (get_instrument("AAPL"), get_instrument("MSFT"))


def test_a_related_pair_is_recognised_and_traded_both_ways():
    a, b = related()
    out = backtest_pair(a, b, PAIR)
    assert out["related_in_training"] and out["hedge_ratio"] == pytest.approx(0.8, abs=0.1)
    assert {t["side"] for t in out["trades"]} == {"buy first, sell second", "sell first, buy second"}
    assert out["metrics"]["return_pct"] > 5 and out["metrics"]["win_rate"] > 0.6
    assert out["equity"][-1] == pytest.approx(1_000_000 + sum(t["net_profit"] for t in out["trades"]), abs=1.0)


def test_unrelated_prices_do_not_earn_money():
    """Averaged over many pairs without any relation, trading their spread must lose about its costs."""
    results = []
    for seed in range(16):
        a = named(walk_series(900, seed=50 + seed), "AAPL")
        b = named(walk_series(900, seed=150 + seed), "MSFT")
        try:
            results.append(backtest_pair(a, b, PAIR)["metrics"]["return_pct"])
        except InvalidRequestError:
            continue  # the two moved in opposite directions, so there is no hedge
    assert len(results) >= 5 and float(np.mean(results)) < 5.0


def test_pair_settings_and_limits():
    a, b = related(500)
    with pytest.raises(InvalidRequestError):
        backtest_pair(a, b, PAIR, enter=1.0, leave=2.0)
    with pytest.raises(InsufficientDataError):
        backtest_pair(a.head(300), b.head(300), PAIR)
    with pytest.raises(InvalidRequestError, match="same currency"):
        backtest_pair(a, b, (PAIR[0], get_instrument("TCS.NS")))
    indian = (get_instrument("TCS.NS"), get_instrument("INFY.NS"))
    out = backtest_pair(named(a, "TCS.NS"), named(b, "INFY.NS"), indian)
    assert not out["tradable"] and "cannot be sold short" in out["limitations"][0]
