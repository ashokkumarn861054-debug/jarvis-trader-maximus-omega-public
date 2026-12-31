"""Trading charges by market.

Indian charges are the ones Zerodha published on its charges page (https://zerodha.com/charges), read on
28 December 2026. They change with budgets and exchange circulars, so check them before relying on a result.
Models marked ``assumed`` are round-number assumptions, not a broker's price list.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from core.contracts.schemas import MarketClass, OrderSide
from core.exceptions import InvalidRequestError
from services.markets.instruments import Instrument, MarketCategory


class Product(StrEnum):
    """How an Indian share trade is settled. It changes the taxes."""

    DELIVERY = "delivery"
    INTRADAY = "intraday"


@dataclass(frozen=True)
class CostBreakdown:
    model: str
    currency: str
    items: dict[str, float]
    assumed: bool
    note: str = ""

    @property
    def total(self) -> float:
        return sum(self.items.values())

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "currency": self.currency,
            "items": {k: round(v, 6) for k, v in self.items.items()},
            "total": round(self.total, 6),
            "assumed": self.assumed,
            "note": self.note,
        }


_GST = 0.18
_SEBI_FEE = 10.0 / 10_000_000.0
_NSE_CASH_FEE, _BSE_CASH_FEE = 0.0000307, 0.0000375
_DEPOSITORY_FEE = 15.34


def _india_cash(instrument: Instrument, side: OrderSide, turnover: float, product: Product) -> CostBreakdown:
    buying = side is OrderSide.BUY
    exchange_rate = _BSE_CASH_FEE if instrument.exchange == "XBOM" else _NSE_CASH_FEE
    exchange = turnover * exchange_rate
    sebi = turnover * _SEBI_FEE
    if product is Product.DELIVERY:
        brokerage = 0.0
        stt = turnover * 0.001
        stamp = turnover * 0.00015 if buying else 0.0
        depository = 0.0 if buying else _DEPOSITORY_FEE
    else:
        brokerage = min(turnover * 0.0003, 20.0)
        stt = 0.0 if buying else turnover * 0.00025
        stamp = turnover * 0.00003 if buying else 0.0
        depository = 0.0
    items = {
        "brokerage": brokerage,
        "securities_transaction_tax": stt,
        "exchange_fee": exchange,
        "sebi_fee": sebi,
        "stamp_duty": stamp,
        "gst": _GST * (brokerage + exchange + sebi),
        "depository_fee": depository,
    }
    return CostBreakdown(
        f"india_equity_{product.value}",
        "INR",
        {k: v for k, v in items.items() if v > 0},
        assumed=False,
        note="Rates published by Zerodha, read 28 December 2026.",
    )


def _india_fund(instrument: Instrument, side: OrderSide, turnover: float, product: Product) -> CostBreakdown:
    """Units of a fund: the share charges with a far smaller transaction tax, on the sale only.

    Funds of gold, bonds, and cash pay no such tax at all. The list does not say which ones they are, so one rupee for
    each lakh too much is possible.
    """
    base = _india_cash(instrument, side, turnover, product)
    items = dict(base.items)
    if product is Product.DELIVERY:
        items.pop("securities_transaction_tax", None)
        if side is OrderSide.SELL:
            items["securities_transaction_tax"] = turnover * 0.00001
    return CostBreakdown(f"india_fund_{product.value}", "INR", items, False, base.note)


def india_futures_costs(side: OrderSide, turnover: float) -> CostBreakdown:
    """NSE futures. ``turnover`` is contracts x lot size x price."""
    brokerage = min(turnover * 0.0003, 20.0)
    exchange, sebi = turnover * 0.0000183, turnover * _SEBI_FEE
    items = {
        "brokerage": brokerage,
        "securities_transaction_tax": 0.0 if side is OrderSide.BUY else turnover * 0.0005,
        "exchange_fee": exchange,
        "sebi_fee": sebi,
        "stamp_duty": turnover * 0.00002 if side is OrderSide.BUY else 0.0,
        "gst": _GST * (brokerage + exchange + sebi),
    }
    return CostBreakdown("india_futures", "INR", {k: v for k, v in items.items() if v > 0}, False)


def _india_contracts(
    name: str, side: OrderSide, turnover: float, *, tax: float, fee: float, stamp: float
) -> CostBreakdown:
    """Currency and commodity futures. Zerodha's charges page, read 29 December 2026."""
    buying = side is OrderSide.BUY
    brokerage, exchange, sebi = min(turnover * 0.0003, 20.0), turnover * fee, turnover * _SEBI_FEE
    items = {
        "brokerage": brokerage,
        "commodity_transaction_tax": 0.0 if buying else turnover * tax,
        "exchange_fee": exchange,
        "sebi_fee": sebi,
        "stamp_duty": turnover * stamp if buying else 0.0,
        "gst": _GST * (brokerage + exchange + sebi),
    }
    return CostBreakdown(name, "INR", {k: v for k, v in items.items() if v > 0}, False)


def india_options_costs(side: OrderSide, premium_turnover: float) -> CostBreakdown:
    """NSE options. ``premium_turnover`` is contracts x lot size x premium."""
    exchange, sebi = premium_turnover * 0.0003553, premium_turnover * _SEBI_FEE
    items = {
        "brokerage": 20.0,
        "securities_transaction_tax": 0.0 if side is OrderSide.BUY else premium_turnover * 0.0015,
        "exchange_fee": exchange,
        "sebi_fee": sebi,
        "stamp_duty": premium_turnover * 0.00003 if side is OrderSide.BUY else 0.0,
        "gst": _GST * (20.0 + exchange + sebi),
    }
    return CostBreakdown("india_options", "INR", {k: v for k, v in items.items() if v > 0}, False)


def trading_costs(
    instrument: Instrument, side: OrderSide, quantity: float, price: float, *, product: Product = Product.DELIVERY
) -> CostBreakdown:
    """Charges for one execution, excluding spread and slippage, which are in the fill price."""
    if not (math.isfinite(quantity) and math.isfinite(price) and quantity >= 0 and price > 0):
        raise InvalidRequestError("Costs need a finite quantity and a positive price.")
    turnover = instrument.notional(quantity, price)
    currency = instrument.quote_currency
    model = instrument.cost_model
    if model == "india_equity_delivery":
        return _india_cash(instrument, side, turnover, product)
    if model == "india_futures":
        return india_futures_costs(side, turnover)
    if model == "india_currency_futures":
        return _india_contracts(model, side, turnover, tax=0.0, fee=0.0000035, stamp=0.000001)
    if model == "india_commodity_futures":
        return _india_contracts(model, side, turnover, tax=0.0001, fee=0.000021, stamp=0.00002)
    if model == "india_farm_futures":
        return _india_contracts(model, side, turnover, tax=0.0, fee=0.000021, stamp=0.00002)
    if model == "india_fund":
        return _india_fund(instrument, side, turnover, product)
    if model == "fx_retail":
        return CostBreakdown(
            "fx_retail", "USD", {"commission": 3.5 * quantity}, True, "Assumes USD 3.50 per lot on each side."
        )
    if model == "us_equity":
        return CostBreakdown(
            "us_equity", "USD", {}, True, "Assumes zero commission. Small regulatory fees on sales are not included."
        )
    if model == "crypto_spot":
        return CostBreakdown(
            "crypto_spot", currency, {"taker_fee": turnover * 0.001}, True, "Assumes a 0.10% fee on each side."
        )
    if model == "generic_equity":
        return CostBreakdown(
            "generic_equity", currency, {"commission": turnover * 0.001}, True, "Assumes 0.10% on each side."
        )
    if model == "futures":
        return CostBreakdown(
            "futures", currency, {"commission": 2.5 * quantity}, True, "Assumes 2.50 per contract on each side."
        )
    return CostBreakdown("generic", currency, {"commission": turnover * 0.0005}, True, "Assumes 0.05% on each side.")


def cost_in_quote_currency(instrument: Instrument, cost: CostBreakdown, quantity: float, price: float) -> float:
    """A charge in the currency the instrument is priced in.

    A dollar commission on a pair priced in another currency is taken as a share of the base amount. That is exact when
    the base currency is the dollar and close enough for comparing costs otherwise.
    """
    if cost.currency == instrument.quote_currency:
        return cost.total
    base_amount = quantity * instrument.contract_size
    return cost.total / max(base_amount, 1e-9) * instrument.notional(quantity, price)


def assumed_spread(instrument: Instrument, price: float) -> float:
    """The full spread to assume where history has no quotes: the instrument's usual one, a tick, or 0.02% of price.

    A fixed number of rupees or dollars would be far too small for an expensive share.
    """
    floor = 0.0 if instrument.pip_size is not None else 0.0002 * price
    return max(instrument.typical_spread, instrument.tick_for(price), floor)


@dataclass(frozen=True)
class HoldingRates:
    """Yearly cost of keeping a position overnight, as a share of the amount it applies to."""

    #: On money borrowed to buy more than the account holds.
    borrowed_money: float
    #: On the value of something that was borrowed in order to sell it short.
    borrowed_asset: float
    #: On the whole value of a currency pair, whichever side is held.
    currency_position: float
    basis: str

    def on(self, side: OrderSide, *, value: float, borrowed: float) -> float:
        """The yearly charge in money for a position of this value, of which ``borrowed`` was bought with a loan."""
        if self.currency_position:
            return self.currency_position * value
        if side is OrderSide.SELL:
            return self.borrowed_asset * value
        return self.borrowed_money * borrowed


def holding_rates(instrument: Instrument, override: float | None = None) -> HoldingRates:
    """What keeping a position overnight costs. ``override`` replaces every yearly rate with one of your own.

    The published figures were read on 30 December 2026. They change, and another broker's differ.
    """
    is_pair = instrument.market is MarketClass.FOREX and instrument.expiry is None
    if override is not None:
        return HoldingRates(override, override, override if is_pair else 0.0, f"{override:.2%} a year, as you entered")
    if is_pair:
        dear = {"TRY": 0.04, "CZK": 0.02, "HUF": 0.02, "SAR": 0.02, "THB": 0.02, "ZAR": 0.02}
        rate = max(dear.get(c or "", 0.01) for c in (instrument.base_currency, instrument.quote_currency))
        return HoldingRates(
            0.0, 0.0, rate,
            f"{rate:.0%} a year of the position, which is OANDA's average administration fee for this pair. The "
            "difference between the two countries' interest rates is not included",
        )  # fmt: skip
    if instrument.category is MarketCategory.FUTURES or instrument.expiry is not None:
        return HoldingRates(0.0, 0.0, 0.0, "nothing, because the price of a future already contains the financing")
    if instrument.market is MarketClass.CRYPTO:
        return HoldingRates(
            0.438, 0.438, 0.0, "0.02% every 4 hours on borrowed money or coins, which is Kraken's usual rollover fee"
        )
    if instrument.quote_currency == "INR":
        return HoldingRates(
            0.146, 0.146, 0.0,
            "0.04% a day on borrowed money, which is Zerodha's rate for its margin trading facility. The same is "
            "assumed for shares sold short",
        )  # fmt: skip
    if instrument.quote_currency == "USD":
        return HoldingRates(
            0.0675, 0.01, 0.0,
            "6.75% a year on borrowed money, which is Alpaca's rate, and an assumed 1% on shares sold short. Shares "
            "that are hard to borrow cost far more",
        )  # fmt: skip
    return HoldingRates(0.10, 0.03, 0.0, "an assumed 10% a year on borrowed money and 3% on something sold short")


def round_trip_cost_fraction(instrument: Instrument, price: float, quantity: float = 1.0) -> float:
    """Charges plus one assumed spread for buying and selling, as a fraction of position value."""
    notional = instrument.notional(quantity, price)
    if notional <= 0:
        return 0.0
    charges = sum(
        cost_in_quote_currency(instrument, trading_costs(instrument, side, quantity, price), quantity, price)
        for side in (OrderSide.BUY, OrderSide.SELL)
    )
    return (charges + assumed_spread(instrument, price) * quantity * instrument.contract_size) / notional
