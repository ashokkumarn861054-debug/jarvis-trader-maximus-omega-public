"""The price an order leaves with.

No order goes to a broker without a price limit. A market order leaves as a limit order at the edge of a narrow band
around the current price, so a sudden jump cannot fill it at any price. A stop order leaves with a limit just past its
trigger for the same reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from core.contracts.schemas import MarketClass, OrderSide, OrderType
from core.exceptions import InvalidRequestError
from services.markets.instruments import Instrument


@dataclass(frozen=True)
class Band:
    #: How far past the current price an order may reach.
    through: Decimal
    #: How far away from the current price a waiting order may be. More than this looks like a slip of the keyboard.
    away: Decimal


_SHARES = Band(Decimal("0.005"), Decimal("0.20"))
_CURRENCIES = Band(Decimal("0.001"), Decimal("0.05"))


def band(instrument: Instrument) -> Band:
    return _CURRENCIES if instrument.market is MarketClass.FOREX else _SHARES


def exact(value: float) -> Decimal:
    """The number a person typed, without the noise of binary fractions."""
    return Decimal(repr(float(value)))


def tick_at(instrument: Instrument, price: Decimal) -> Decimal:
    return exact(instrument.tick_for(float(price)))


def on_tick(instrument: Instrument, price: Decimal) -> bool:
    return price > 0 and price % tick_at(instrument, price) == 0


def _rounded(instrument: Instrument, price: Decimal, rounding: str) -> Decimal:
    tick = tick_at(instrument, price)
    return (price / tick).to_integral_value(rounding) * tick


@dataclass(frozen=True)
class PricePlan:
    """What is sent: always a limit, and a trigger for a stop order."""

    order_type: OrderType
    limit: Decimal
    trigger: Decimal | None = None


def edge(instrument: Instrument, side: OrderSide, price: Decimal, through: Decimal) -> Decimal:
    """The last tick inside the band, on the far side of ``price``."""
    if side is OrderSide.BUY:
        return max(_rounded(instrument, price * (1 + through), ROUND_FLOOR), _rounded(instrument, price, ROUND_CEILING))
    return min(_rounded(instrument, price * (1 - through), ROUND_CEILING), _rounded(instrument, price, ROUND_FLOOR))


def plan_price(
    instrument: Instrument,
    side: OrderSide,
    order_type: OrderType,
    *,
    bid: Decimal,
    ask: Decimal,
    limit: Decimal | None,
    trigger: Decimal | None,
    lower: Decimal | None = None,
    upper: Decimal | None = None,
) -> PricePlan:
    through = band(instrument).through
    if order_type is OrderType.LIMIT:
        if limit is None:
            raise InvalidRequestError("A limit order needs a limit price.")
        return PricePlan(OrderType.LIMIT, limit)
    if order_type is OrderType.STOP:
        if trigger is None:
            raise InvalidRequestError("A stop order needs a stop price.")
        wanted = limit if limit is not None else edge(instrument, side, trigger, through)
        return PricePlan(OrderType.STOP, _inside(wanted, lower, upper), trigger)
    touch = ask if side is OrderSide.BUY else bid
    return PricePlan(OrderType.LIMIT, _inside(edge(instrument, side, touch, through), lower, upper))


def _inside(price: Decimal, lower: Decimal | None, upper: Decimal | None) -> Decimal:
    """Keep a price that this application worked out within the exchange's limits for the day."""
    if upper is not None:
        price = min(price, upper)
    return price if lower is None else max(price, lower)


def price_problems(
    instrument: Instrument, side: OrderSide, plan: PricePlan, *, bid: Decimal, ask: Decimal
) -> list[str]:
    """How a price is out of line with the market, or nothing. One tick of rounding is allowed."""
    allowed = band(instrument)
    buying = side is OrderSide.BUY
    touch = ask if buying else bid
    slack = tick_at(instrument, touch)
    found = []
    if plan.order_type is OrderType.STOP:
        trigger = plan.trigger or Decimal(0)
        if trigger <= ask if buying else trigger >= bid:
            found.append("The market has already passed the stop price.")
        past = plan.limit - trigger if buying else trigger - plan.limit
        if past < 0:
            found.append("The limit of a stop order must be on the far side of its stop price.")
        if past > trigger * allowed.through + slack:
            found.append(f"The limit is more than {allowed.through:.2%} past the stop price.")
        distance = abs(trigger - touch)
    else:
        past = plan.limit - touch if buying else touch - plan.limit
        if past > touch * allowed.through + slack:
            found.append(
                f"The limit is {past / touch:.2%} past the current price of {touch:f}. The most allowed is "
                f"{allowed.through:.2%}."
            )
        distance = -past
    if distance > touch * allowed.away:
        found.append(
            f"The price is {distance / touch:.0%} away from the market. The most allowed is {allowed.away:.0%}."
        )
    return found
