"""Back-tests of several instruments together: rebalanced portfolios, momentum rotation, and pairs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray
from core.contracts.schemas import OrderSide
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.execution.costs import assumed_spread, cost_in_quote_currency, trading_costs
from services.markets.instruments import Instrument
from services.quantitative.portfolio import METHODS, allocate, round_down
from services.quantitative.statistics import engle_granger
from services.research.backtest import performance

ROTATION = "momentum_rotation"


@dataclass(frozen=True)
class Panel:
    """Several series cut to the bars they all have."""

    names: tuple[str, ...]
    stamps: tuple[datetime, ...]
    opens: FloatArray
    closes: FloatArray
    dropped: dict[str, int]
    is_real: bool
    sources: tuple[str, ...]


def align(series: Mapping[str, CandleSeries], minimum: int = 60) -> Panel:
    """Keep the timestamps that every series has. Nothing is filled in."""
    if len(series) < 2:
        raise InvalidRequestError("At least two instruments are needed.")
    if len({s.timeframe for s in series.values()}) > 1:
        raise InvalidRequestError("All series must have the same bar size.")
    tables = {name: {c.timestamp: c for c in s.candles} for name, s in series.items()}
    shared = sorted(set.intersection(*(set(t) for t in tables.values())))
    if len(shared) < minimum:
        raise InsufficientDataError(f"The instruments share only {len(shared)} bars; {minimum} are needed.")
    names = tuple(series)
    return Panel(
        names,
        tuple(shared),
        np.array([[tables[n][t].open for n in names] for t in shared]),
        np.array([[tables[n][t].close for n in names] for t in shared]),
        {n: len(tables[n]) - len(shared) for n in names},
        all(s.is_real for s in series.values()),
        tuple(sorted({s.source for s in series.values()})),
    )


@dataclass(frozen=True)
class PortfolioResult:
    method: str
    names: tuple[str, ...]
    stamps: tuple[datetime, ...]
    equity: FloatArray
    weights: tuple[dict[str, Any], ...]
    metrics: dict[str, Any]
    benchmark: dict[str, Any]
    total_costs: float
    yearly_turnover: float
    notes: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "instruments": list(self.names),
            "period": {"start": self.stamps[0].isoformat(), "end": self.stamps[-1].isoformat()},
            "metrics": self.metrics,
            "equal_weight_benchmark": self.benchmark,
            "total_costs": round(self.total_costs, 2),
            "yearly_turnover": round(self.yearly_turnover, 3),
            "latest_weights": self.weights[-1] if self.weights else None,
            "rebalances": len(self.weights),
            "notes": list(self.notes),
        }


def backtest_portfolio(
    series: Mapping[str, CandleSeries],
    instruments: Mapping[str, Instrument],
    *,
    method: str = "risk_parity",
    lookback: int = 120,
    rebalance_every: int = 21,
    capital: float = 1_000_000.0,
    ceiling: float = 0.5,
    hold: int = 3,
) -> PortfolioResult:
    """Hold a portfolio, reset its weights every so often, and pay for every change.

    Weights use closes up to and including bar ``i`` and are traded at the open of bar ``i + 1``. ``momentum_rotation``
    holds the ``hold`` instruments with the best past return, equally weighted, and only those that rose.
    """
    if method not in METHODS and method != ROTATION:
        raise InvalidRequestError(f"The method must be one of: {', '.join([*METHODS, ROTATION])}.")
    currencies = {instruments[n].quote_currency for n in series}
    if len(currencies) > 1:
        raise InvalidRequestError(
            f"All instruments must be priced in one currency, not {', '.join(sorted(currencies))}."
        )
    if not 1 <= rebalance_every <= 260 or not 20 <= lookback <= 1000:
        raise InvalidRequestError("Rebalance every 1 to 260 bars and look back 20 to 1,000 bars.")
    panel = align(series, lookback + 40)
    items = [instruments[n] for n in panel.names]
    periods = items[0].calendar.periods_per_year(next(iter(series.values())).timeframe)
    returns = np.diff(np.log(panel.closes), axis=0)
    count, width = panel.closes.shape
    units, cash, costs, traded = np.zeros(width), capital, 0.0, 0.0
    equity, history = [capital], []
    notes: set[str] = set()
    due = lookback
    for i in range(lookback, count - 1):
        if i >= due:
            wanted = _target_weights(
                panel, returns[i - lookback : i], i, method, lookback, ceiling, hold, periods, notes
            )
            units, cash, paid, moved = _rebalance(items, units, cash, panel.opens[i + 1], wanted)
            costs, traded, due = costs + paid, traded + moved, i + rebalance_every
            history.append(
                {
                    "date": panel.stamps[i + 1].isoformat(),
                    **{n: round(float(w), 4) for n, w in zip(panel.names, wanted, strict=True)},
                }
            )
        sizes = np.array([item.contract_size for item in items])
        equity.append(cash + float(np.sum(units * sizes * panel.closes[i + 1])))
    curve = np.maximum(np.asarray(equity), 1e-9)
    years = (len(curve) - 1) / periods
    base = _equal_weight_curve(panel, lookback, capital)
    return PortfolioResult(
        method, panel.names, panel.stamps[lookback:], curve, tuple(history), performance(curve, [], periods),
        performance(base, [], periods), costs, traded / float(np.mean(curve)) / years, tuple(sorted(notes)),
    )  # fmt: skip


def _target_weights(
    panel: Panel, window: FloatArray, i: int, method: str, lookback: int, ceiling: float, hold: int,
    periods: float, notes: set[str],
) -> FloatArray:  # fmt: skip
    width = len(panel.names)
    if method == ROTATION:
        gains = panel.closes[i] / panel.closes[i - lookback] - 1.0
        chosen = [int(k) for k in np.argsort(-gains)[: max(1, min(hold, width))] if gains[k] > 0]
        weights = np.zeros(width)
        weights[chosen] = 1.0 / max(1, min(hold, width))
        return weights
    result = allocate(window, panel.names, method=method, ceiling=max(ceiling, 1.0 / width + 0.01), periods=periods)
    notes.update(result.get("warnings", []))
    return np.array([result["weights"][n] for n in panel.names])


def _rebalance(
    items: Sequence[Instrument], units: FloatArray, cash: float, opens: FloatArray, wanted: FloatArray
) -> tuple[FloatArray, float, float, float]:
    """Trade towards the wanted weights: sales first, then purchases that the cash allows, whole lots only."""
    sizes = np.array([item.contract_size for item in items])
    total = cash + float(np.sum(units * sizes * opens))
    # A little is kept back for charges, so the last purchase does not overdraw the account.
    goal = wanted * total * 0.995 / (opens * sizes)
    after, paid, moved = units.copy(), 0.0, 0.0
    order = np.argsort(goal - units)
    for k in order:
        item, price = items[int(k)], float(opens[k])
        change = float(goal[k] - units[k])
        side = OrderSide.BUY if change > 0 else OrderSide.SELL
        quantity = round_down(abs(change), item.lot_step)
        if side is OrderSide.SELL and wanted[k] <= 1e-9:
            quantity = float(units[k])
        # Small corrections cost more than they are worth.
        if quantity < item.min_quantity or (wanted[k] > 1e-9 and quantity * price * sizes[k] < 0.005 * total):
            continue
        fill = price + (1 if side is OrderSide.BUY else -1) * assumed_spread(item, price) * 0.75
        if side is OrderSide.BUY:
            quantity = min(quantity, round_down(cash * 0.998 / (fill * sizes[k]), item.lot_step))
            if quantity < item.min_quantity:
                continue
        value = quantity * fill * sizes[k]
        fee = cost_in_quote_currency(item, trading_costs(item, side, quantity, fill), quantity, fill)
        cash += (-value if side is OrderSide.BUY else value) - fee
        after[k] += quantity if side is OrderSide.BUY else -quantity
        paid += fee + abs(fill - price) * quantity * float(sizes[k])
        moved += value
    return after, cash, paid, moved


def _equal_weight_curve(panel: Panel, start: int, capital: float) -> FloatArray:
    """Equal money in everything on the first day and nothing after that. No charges, which favours it slightly."""
    growth = panel.closes[start + 1 :] / panel.opens[start + 1]
    return np.concatenate([[capital], capital * growth.mean(axis=1)])


# Pairs ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PairTrade:
    side: int
    entry: datetime
    exit: datetime
    net: float
    reason: str


def backtest_pair(
    first: CandleSeries, second: CandleSeries, instruments: tuple[Instrument, Instrument], *,
    training: int = 250, lookback: int = 60, enter: float = 2.0, leave: float = 0.5, give_up: float = 4.0,
    capital: float = 1_000_000.0,
) -> dict[str, Any]:  # fmt: skip
    """Trade the spread between two related instruments when it is unusually wide.

    The relation is estimated on the first ``training`` bars, which are never traded. After that the hedge ratio is the
    fixed one from training, and the spread's average and deviation come from the last ``lookback`` bars.
    """
    if not 0 <= leave < enter < give_up:
        raise InvalidRequestError("Use leave < enter < give up, for example 0.5, 2, and 4.")
    panel = align({first.symbol: first, second.symbol: second}, training + lookback + 40)
    if instruments[0].quote_currency != instruments[1].quote_currency:
        raise InvalidRequestError("Both instruments must be priced in the same currency.")
    logs = np.log(panel.closes)
    test = engle_granger(logs[:training, 0], logs[:training, 1])
    ratio = test.hedge_ratio
    if ratio <= 0:
        raise InvalidRequestError("The two instruments do not move together, so one cannot hedge the other.")
    spread = logs[:, 0] - ratio * logs[:, 1]
    sizes = np.array([item.contract_size for item in instruments])
    periods = instruments[0].calendar.periods_per_year(first.timeframe)
    side, units, cash = 0, np.zeros(2), capital
    entry_equity, entry_bar = capital, 0
    equity, trades, costs = [capital], [], 0.0
    blocked = False

    def trade(change: FloatArray, opens: FloatArray) -> float:
        """Exchange units of both legs at the open and return what it cost."""
        nonlocal cash
        fees = 0.0
        for k, item in enumerate(instruments):
            quantity = abs(float(change[k]))
            if quantity == 0:
                continue
            way = OrderSide.BUY if change[k] > 0 else OrderSide.SELL
            price = float(opens[k])
            fill = price + (1 if way is OrderSide.BUY else -1) * assumed_spread(item, price) * 0.75
            fee = cost_in_quote_currency(item, trading_costs(item, way, quantity, fill), quantity, fill)
            cash -= float(change[k]) * fill * float(sizes[k]) + fee
            fees += fee + abs(fill - price) * quantity * float(sizes[k])
        return fees

    for i in range(training, len(spread) - 1):
        window = spread[i - lookback + 1 : i + 1]
        deviation = float(np.std(window, ddof=1))
        score = (float(spread[i]) - float(np.mean(window))) / deviation if deviation > 1e-12 else 0.0
        blocked = blocked and abs(score) > leave
        opens = panel.opens[i + 1]
        reason = None
        if side and abs(score) >= give_up:
            reason, blocked = "spread kept widening", True
        elif side and score * side >= -leave:
            reason = "spread returned"
        elif side and i - entry_bar >= 3 * lookback:
            reason, blocked = "took too long", True
        if reason:
            costs += trade(-units, opens)
            trades.append(
                PairTrade(side, panel.stamps[entry_bar + 1], panel.stamps[i + 1], cash - entry_equity, reason)
            )
            side, units = 0, np.zeros(2)
        elif side == 0 and not blocked and enter <= abs(score) < give_up:
            side = -1 if score > 0 else 1
            entry_equity, entry_bar = cash, i
            gross = cash / (1.0 + ratio)
            units = np.array(
                [
                    side * round_down(gross / (opens[0] * sizes[0]), instruments[0].lot_step),
                    -side * round_down(gross * ratio / (opens[1] * sizes[1]), instruments[1].lot_step),
                ]
            )
            if np.any(np.abs(units) < [item.min_quantity for item in instruments]):
                side, units = 0, np.zeros(2)
            else:
                costs += trade(units, opens)
        equity.append(cash + float(np.sum(units * sizes * panel.closes[i + 1])))
    if side:
        costs += trade(-units, panel.closes[-1])
        trades.append(
            PairTrade(side, panel.stamps[entry_bar + 1], panel.stamps[-1], cash - entry_equity, "end of data")
        )
        equity[-1] = cash
    curve = np.maximum(np.asarray(equity), 1e-9)
    shorts = [item.symbol for item in instruments if not item.short_selling_allowed]
    return {
        "instruments": list(panel.names),
        "hedge_ratio": round(ratio, 4),
        "cointegration": test.as_dict(),
        "related_in_training": test.cointegrated,
        "training_bars": training,
        "period": {"start": panel.stamps[training].isoformat(), "end": panel.stamps[-1].isoformat()},
        "metrics": performance(curve, [t.net for t in trades], periods),
        "trades": [
            {
                "side": "buy first, sell second" if t.side > 0 else "sell first, buy second",
                "entry": t.entry.isoformat(), "exit": t.exit.isoformat(),
                "net_profit": round(t.net, 2), "reason": t.reason,
            }
            for t in trades
        ],
        "total_costs": round(costs, 2),
        "equity": [round(float(v), 2) for v in curve],
        "is_real_data": panel.is_real,
        "tradable": not shorts,
        "limitations": (
            [f"{', '.join(shorts)} cannot be sold short overnight, so this can only be studied, not traded."]
            if shorts else []
        ) + [
            "Borrowing fees for the short leg are not included.",
            "Two series can look related for years and then part for good.",
        ],
    }  # fmt: skip
