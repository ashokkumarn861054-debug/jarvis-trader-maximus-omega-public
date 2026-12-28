"""Rules for turning bars and quotes into fills.

The paper account and the back-tester share these functions, so a strategy is tested with the same
assumptions it is later paper-traded with. Where a bar does not say which price came first, the rule picks the
outcome that is worse for the trader.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from core.contracts.schemas import OHLCVCandle, OrderSide, OrderType


@dataclass(frozen=True)
class BarFill:
    price: float
    reason: str
    #: True when the fill happened at the bar's open, so the whole bar is still ahead of the position.
    at_open: bool


def entry_on_bar(
    order_type: OrderType, side: OrderSide, bar: OHLCVCandle, limit_price: float | None, stop_price: float | None
) -> BarFill | None:
    """Where a resting order fills inside ``bar``, before slippage. ``None`` if it does not."""
    buying = side is OrderSide.BUY
    if order_type is OrderType.MARKET:
        return BarFill(bar.open, "market_open", True)
    if order_type is OrderType.LIMIT:
        if limit_price is None:
            raise ValueError("A limit order needs a limit price.")
        if (bar.open <= limit_price) if buying else (bar.open >= limit_price):
            return BarFill(bar.open, "limit_at_open", True)
        # A touch is not enough: others are ahead in the queue. The price has to trade through the limit.
        if (bar.low < limit_price) if buying else (bar.high > limit_price):
            return BarFill(limit_price, "limit", False)
        return None
    if stop_price is None:
        raise ValueError("A stop order needs a stop price.")
    if (bar.open >= stop_price) if buying else (bar.open <= stop_price):
        return BarFill(bar.open, "stop_gap", True)
    if (bar.high >= stop_price) if buying else (bar.low <= stop_price):
        return BarFill(stop_price, "stop", False)
    return None


def exit_on_bar(
    side: OrderSide,
    bar: OHLCVCandle,
    stop_loss: float | None,
    take_profit: float | None,
    *,
    entered_inside_bar: bool = False,
) -> BarFill | None:
    """Whether a position's stop or target is reached inside ``bar``.

    * A gap through the stop fills at the open, which is worse than the stop.
    * If both levels are inside the bar, the stop is assumed to have come first.
    * If the position was opened part-way through this bar, only the stop is considered, because the target
      may have been touched before the entry.
    """
    long = side is OrderSide.BUY
    if stop_loss is not None:
        if not entered_inside_bar and ((bar.open <= stop_loss) if long else (bar.open >= stop_loss)):
            return BarFill(bar.open, "stop_loss_gap", True)
        if (bar.low <= stop_loss) if long else (bar.high >= stop_loss):
            return BarFill(stop_loss, "stop_loss", False)
    if take_profit is not None and not entered_inside_bar:
        if (bar.open >= take_profit) if long else (bar.open <= take_profit):
            return BarFill(bar.open, "take_profit_gap", True)
        if (bar.high > take_profit) if long else (bar.low < take_profit):
            return BarFill(take_profit, "take_profit", False)
    return None


@dataclass(frozen=True)
class Slippage:
    """Adverse price change between the decision and the fill, per unit."""

    spread_part: float
    impact_part: float
    participation: float | None

    @property
    def total(self) -> float:
        return self.spread_part + self.impact_part


def estimate_slippage(
    price: float,
    spread: float,
    quantity: float,
    *,
    average_daily_quantity: float | None = None,
    daily_volatility: float | None = None,
    spread_fraction: float = 0.25,
    impact_coefficient: float = 1.0,
) -> Slippage:
    """A quarter of the spread plus square-root market impact.

    Impact is ``coefficient x daily volatility x sqrt(order size / average daily volume)``, the usual
    square-root approximation. It is left out when volume is unknown.
    """
    base = max(0.0, spread) * spread_fraction
    if not average_daily_quantity or average_daily_quantity <= 0 or not daily_volatility:
        return Slippage(base, 0.0, None)
    participation = quantity / average_daily_quantity
    impact = impact_coefficient * daily_volatility * math.sqrt(participation) * price
    return Slippage(base, impact, participation)


def reward_to_risk(entry: float | None, stop_loss: float | None, take_profit: float | None) -> float | None:
    """How far the target is for each unit of distance to the stop. Price distances only, before charges."""
    if entry is None or stop_loss is None or take_profit is None or math.isclose(entry, stop_loss):
        return None
    return round(abs(take_profit - entry) / abs(entry - stop_loss), 2)
