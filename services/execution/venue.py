"""Execution venues.

A venue only turns an approved order into a fill. The paper venue is the only one in this build. It checks the
risk authority's signature itself, so holding a reference to the venue is not enough to open a position.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from core.contracts.schemas import DemoOrderRequest, OrderSide, RiskDecision
from core.exceptions import InvalidRequestError
from services.execution.costs import CostBreakdown, trading_costs
from services.execution.fills import Slippage
from services.markets.instruments import Instrument
from services.risk.authority import IndependentRiskAuthority


@dataclass(frozen=True)
class Execution:
    side: OrderSide
    quantity: float
    #: Price the order was decided on, before slippage.
    reference_price: float
    fill_price: float
    slippage_per_unit: float
    costs: CostBreakdown


class ExecutionVenue(Protocol):
    name: str
    is_simulated: bool

    def connected(self) -> bool: ...

    def open_position(
        self,
        user_id: str,
        order: DemoOrderRequest,
        decision: RiskDecision,
        instrument: Instrument,
        reference_price: float,
        slippage: Slippage,
        *,
        price_limit: float | None,
        now: datetime,
    ) -> Execution: ...

    def close_position(
        self,
        side: OrderSide,
        quantity: float,
        instrument: Instrument,
        reference_price: float,
        slippage: Slippage,
        *,
        price_limit: float | None,
    ) -> Execution: ...


def adverse_price(instrument: Instrument, side: OrderSide, price: float, limit: float | None = None) -> float:
    """Round to the tick against the trader, without going past a limit price."""
    tick = instrument.tick_for(price)
    steps = price / tick
    rounded = math.ceil(steps - 1e-9) if side is OrderSide.BUY else math.floor(steps + 1e-9)
    value = instrument.round_price(max(tick, rounded * tick))
    if limit is None:
        return value
    return min(value, limit) if side is OrderSide.BUY else max(value, limit)


def simulate_execution(
    side: OrderSide,
    quantity: float,
    instrument: Instrument,
    reference_price: float,
    slippage: Slippage,
    price_limit: float | None = None,
) -> Execution:
    """Price and charges for a trade at ``reference_price``, moved against the trader by the slippage."""
    if not (math.isfinite(reference_price) and reference_price > 0):
        raise InvalidRequestError("The reference price is not valid.")
    sign = 1.0 if side is OrderSide.BUY else -1.0
    raw = max(instrument.tick_for(reference_price), reference_price + sign * slippage.total)
    price = adverse_price(instrument, side, raw, price_limit)
    return Execution(
        side=side,
        quantity=quantity,
        reference_price=reference_price,
        fill_price=price,
        slippage_per_unit=abs(price - reference_price),
        costs=trading_costs(instrument, side, quantity, price),
    )


class PaperVenue:
    """Fills orders against observed prices, with spread, slippage, and charges."""

    name = "paper"
    is_simulated = True

    def __init__(self, authority: IndependentRiskAuthority) -> None:
        self._authority = authority

    def connected(self) -> bool:
        return True

    def open_position(
        self,
        user_id: str,
        order: DemoOrderRequest,
        decision: RiskDecision,
        instrument: Instrument,
        reference_price: float,
        slippage: Slippage,
        *,
        price_limit: float | None,
        now: datetime,
    ) -> Execution:
        self._authority.verify_approval(decision, user_id, order, now)
        return simulate_execution(order.side, order.quantity_lots, instrument, reference_price, slippage, price_limit)

    def close_position(
        self,
        side: OrderSide,
        quantity: float,
        instrument: Instrument,
        reference_price: float,
        slippage: Slippage,
        *,
        price_limit: float | None,
    ) -> Execution:
        """Close or reduce a position held on ``side``. Reducing risk never needs an approval."""
        closing = OrderSide.SELL if side is OrderSide.BUY else OrderSide.BUY
        return simulate_execution(closing, quantity, instrument, reference_price, slippage, price_limit)
