"""Spread, depth, impact, and execution quality.

Functions that take an order book or trades need real ones. Estimates from bars are named as estimates.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, OrderBookSnapshot, TradePrint
from core.contracts.schemas import OrderSide
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative.arrays import log_returns


def book_summary(book: OrderBookSnapshot, levels: int = 10) -> dict[str, Any]:
    """Spread, depth, imbalance, and the size-weighted middle price of a real order book."""
    if not book.bids or not book.asks:
        raise InsufficientDataError("One side of the order book is empty.")
    bids, asks = book.bids[:levels], book.asks[:levels]
    bid_depth, ask_depth = sum(q for _, q in bids), sum(q for _, q in asks)
    top_bid, top_ask = book.bids[0], book.asks[0]
    touch = top_bid[1] + top_ask[1]
    micro = (top_bid[0] * top_ask[1] + top_ask[0] * top_bid[1]) / touch if touch > 0 else book.mid
    total = bid_depth + ask_depth
    return {
        "mid": book.mid,
        "microprice": micro,
        "spread": book.best_ask - book.best_bid,
        "spread_bps": (book.best_ask - book.best_bid) / book.mid * 10_000,
        "bid_depth": bid_depth,
        "ask_depth": ask_depth,
        "bid_value": sum(p * q for p, q in bids),
        "ask_value": sum(p * q for p, q in asks),
        "imbalance": (bid_depth - ask_depth) / total if total > 0 else 0.0,
        "levels": min(len(bids), len(asks)),
        "measured": True,
    }


def walk_book(book: OrderBookSnapshot, side: OrderSide, quantity: float) -> dict[str, Any]:
    """Average price if ``quantity`` were taken from the visible book right now."""
    if not quantity > 0:
        raise InvalidRequestError("The quantity must be positive.")
    rows = book.asks if side is OrderSide.BUY else book.bids
    left, spent, used = quantity, 0.0, 0
    for price, size in rows:
        take = min(left, size)
        spent += take * price
        left -= take
        used += 1
        if left <= 1e-12:
            break
    filled = quantity - max(0.0, left)
    average = spent / filled if filled > 0 else None
    sign = 1.0 if side is OrderSide.BUY else -1.0
    return {
        "filled": filled,
        "unfilled": max(0.0, left),
        "average_price": average,
        "levels_used": used,
        "cost_bps": (average / book.mid - 1.0) * sign * 10_000 if average is not None else None,
        "enough_depth": left <= 1e-12,
    }


def liquidity_map(book: OrderBookSnapshot, buckets: int = 20, reach: float = 0.01) -> list[dict[str, float]]:
    """Resting value near the price, grouped into equal price steps on each side."""
    mid, out = book.mid, []
    step = mid * reach / buckets
    for side, rows, sign in (("bid", book.bids, -1.0), ("ask", book.asks, 1.0)):
        for k in range(buckets):
            low, high = sorted((mid + sign * k * step, mid + sign * (k + 1) * step))
            value = sum(p * q for p, q in rows if low <= p < high)
            out.append({"side": 1.0 if side == "ask" else -1.0, "price": (low + high) / 2.0, "value": value})
    return out


def roll_spread(series: CandleSeries) -> float | None:
    """Roll's estimate of the effective spread as a fraction of price, from bounces between trades.

    ``None`` when price changes do not bounce, which is common for liquid markets on longer bars.
    """
    series.require(50, "Roll's spread estimate")
    change = log_returns(series.closes)
    covariance = float(np.cov(change[1:], change[:-1])[0, 1])
    return 2.0 * math.sqrt(-covariance) if covariance < 0 else None


def corwin_schultz_spread(series: CandleSeries) -> float:
    """Spread estimated from highs and lows (Corwin and Schultz 2012), as a fraction of price. Never negative."""
    series.require(30, "The high-low spread estimate")
    high, low, close = np.log(series.highs), np.log(series.lows), np.log(series.closes)
    # Remove overnight jumps, which would look like a wide range.
    gap = np.maximum(0.0, low[1:] - close[:-1]) + np.minimum(0.0, high[1:] - close[:-1])
    h1, l1, h2, l2 = high[:-1], low[:-1], high[1:] - gap, low[1:] - gap
    beta = (h1 - l1) ** 2 + (h2 - l2) ** 2
    gamma = (np.maximum(h1, h2) - np.minimum(l1, l2)) ** 2
    k = 3.0 - 2.0 * math.sqrt(2.0)
    alpha = (np.sqrt(2.0 * beta) - np.sqrt(beta)) / k - np.sqrt(gamma / k)
    spread = 2.0 * (np.exp(alpha) - 1.0) / (1.0 + np.exp(alpha))
    return float(np.mean(np.maximum(spread, 0.0)))


def amihud_illiquidity(series: CandleSeries) -> float:
    """Average absolute return per million of traded value. Higher means less liquid."""
    series.require(20, "The illiquidity measure")
    value = series.closes[1:] * series.volumes[1:]
    known = value > 0
    if not series.has_volume or known.sum() < 15:
        raise InsufficientDataError("The illiquidity measure needs traded volume.")
    return float(np.mean(np.abs(log_returns(series.closes))[known] / (value[known] / 1e6)))


def kyle_lambda(trades: Sequence[TradePrint], bucket: int = 20) -> dict[str, float]:
    """Price change per unit of net buying, from real trades grouped into buckets."""
    if len(trades) < 10 * bucket:
        raise InsufficientDataError(f"The impact estimate needs at least {10 * bucket} trades.")
    ordered = sorted(trades, key=lambda t: t.timestamp)
    signed, change = [], []
    for start in range(0, len(ordered) - bucket + 1, bucket):
        part = ordered[start : start + bucket]
        signed.append(sum(t.quantity if t.buyer_initiated else -t.quantity for t in part))
        change.append(part[-1].price - part[0].price)
    x, y = np.array(signed), np.array(change)
    spread = float(np.var(x))
    if spread <= 0:
        raise InsufficientDataError("Net buying did not vary, so impact cannot be estimated.")
    slope = float(np.cov(x, y, ddof=0)[0, 1]) / spread
    correlation = float(np.corrcoef(x, y)[0, 1]) if np.std(y) > 0 else 0.0
    return {"lambda": slope, "r_squared": correlation**2, "buckets": float(len(x))}


def square_root_impact(quantity: float, average_daily_quantity: float, daily_volatility: float) -> float:
    """Expected price impact as a fraction of price: volatility times the square root of participation."""
    if quantity < 0 or average_daily_quantity <= 0 or daily_volatility < 0:
        raise InvalidRequestError("Impact needs a quantity, average daily volume, and volatility.")
    return daily_volatility * math.sqrt(quantity / average_daily_quantity)


def auction_estimate(book: OrderBookSnapshot) -> dict[str, Any]:
    """Where a crossed book would clear, by maximum matched volume. Useful only during an auction."""
    prices = sorted({p for p, _ in book.bids} | {p for p, _ in book.asks})
    if not prices:
        raise InsufficientDataError("The order book is empty.")
    best: tuple[float, float, float] | None = None
    for price in prices:
        demand = sum(q for p, q in book.bids if p >= price)
        supply = sum(q for p, q in book.asks if p <= price)
        matched, surplus = min(demand, supply), demand - supply
        if best is None or (matched, -abs(surplus)) > (best[1], -abs(best[2])):
            best = (price, matched, surplus)
    if best is None:
        raise InsufficientDataError("There is no price at which orders could be matched.")
    return {"price": best[0], "matched": best[1], "surplus": best[2], "crossed": book.best_bid >= book.best_ask}


def closing_auction_share(series: CandleSeries, days: Sequence[object]) -> dict[str, float]:
    """How much of each day's volume trades in its first and last bar. ``days`` labels each bar."""
    if not series.has_volume or len(series) < 20:
        raise InsufficientDataError("This study needs intraday bars with volume.")
    volumes = series.volumes
    first, last, count = [], [], 0
    start = 0
    for i in range(1, len(days) + 1):
        if i == len(days) or days[i] != days[start]:
            total = float(volumes[start:i].sum())
            if i - start >= 3 and total > 0:
                first.append(float(volumes[start]) / total)
                last.append(float(volumes[i - 1]) / total)
                count += 1
            start = i
    if count < 3:
        raise InsufficientDataError("This study needs at least three full sessions.")
    return {
        "sessions": float(count),
        "open_share": float(np.mean(first)),
        "close_share": float(np.mean(last)),
    }


def execution_quality(
    side: OrderSide, decision_price: float, fills: Sequence[tuple[float, float]], *, benchmark: float | None = None
) -> dict[str, float | None]:
    """Shortfall against the price when the decision was made, in basis points. Positive is a cost."""
    quantity = sum(q for _, q in fills)
    if quantity <= 0 or decision_price <= 0:
        raise InvalidRequestError("Execution quality needs fills and a decision price.")
    average = sum(p * q for p, q in fills) / quantity
    sign = 1.0 if side is OrderSide.BUY else -1.0
    return {
        "average_price": average,
        "quantity": quantity,
        "shortfall_bps": (average / decision_price - 1.0) * sign * 10_000,
        "versus_benchmark_bps": (average / benchmark - 1.0) * sign * 10_000 if benchmark else None,
    }
