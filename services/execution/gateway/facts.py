"""Everything the gateway needs to know before it judges an order, gathered before any transaction starts.

A question that got no answer is kept as a problem with its reason. It is never filled in with a guess, and each check
that needs the answer fails.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from core.contracts.broker import Balances, BrokerHolding, BrokerQuote, Capability, OrderEstimate, OrderTicket
from core.contracts.schemas import MarketClass, MarketQuote, OrderSide
from core.contracts.vocabulary import DataClass
from core.exceptions import ApexError, BrokerError, BrokerSignInError
from infrastructure.database.models import BrokerAccountRecord
from services.brokers.adapter import BrokerAdapter
from services.execution.paper.pricing import PriceDesk, SharedMoves
from services.execution.reference import ReferenceStats
from services.market_data.service import MarketDataService
from services.markets.fx import CurrencyConverter
from services.markets.instruments import Instrument, find_instrument
from services.risk.authority import PositionState

#: A broker's price older than this, while the market is open, is not used.
MAX_QUOTE_AGE_SECONDS = 60.0
#: Two sources for one price have to agree this closely.
MAX_DISAGREEMENT = Decimal("0.015")


@dataclass(frozen=True)
class Picture:
    """What a broker said about an account a moment ago."""

    at: datetime
    balances: Balances | None = None
    holdings: tuple[BrokerHolding, ...] = ()
    #: False when the broker's interface cannot list holdings, as in some sandboxes.
    lists_holdings: bool = False

    @property
    def worth(self) -> Decimal | None:
        """The account's total value, or ``None`` when a holding has no price."""
        if self.balances is None:
            return None
        if self.balances.equity is not None:
            return self.balances.equity
        total = self.balances.cash + self.balances.margin_used
        for holding in self.holdings:
            if holding.is_margin and holding.unrealized is not None:
                total += holding.unrealized
            elif holding.last_price is None:
                return None
            elif holding.is_margin:
                total += (holding.last_price - holding.average_price) * holding.quantity
            else:
                total += holding.last_price * holding.quantity
        return total

    @property
    def change_today(self) -> Decimal:
        """How much the holdings that have a previous close gained or lost since then."""
        return sum(
            (
                (h.last_price - h.previous_close) * h.quantity
                for h in self.holdings
                if h.last_price is not None and h.previous_close is not None and h.previous_close > 0
            ),
            Decimal(0),
        )

    @property
    def quantities(self) -> dict[str, Decimal]:
        """Net quantity of each instrument, long-term holdings and today's positions together."""
        found: dict[str, Decimal] = {}
        for holding in self.holdings:
            found[holding.symbol] = found.get(holding.symbol, Decimal(0)) + holding.quantity
        return {symbol: quantity for symbol, quantity in found.items() if quantity != 0}

    def average_price(self, symbol: str) -> Decimal | None:
        rows = [h for h in self.holdings if h.symbol == symbol and h.average_price > 0 and h.quantity != 0]
        weight = sum((abs(h.quantity) for h in rows), Decimal(0))
        return sum((h.average_price * abs(h.quantity) for h in rows), Decimal(0)) / weight if weight else None


@dataclass(frozen=True)
class OrderFacts:
    instrument: Instrument
    picture: Picture
    #: The broker's name for the instrument, or nothing when it does not trade it.
    broker_symbol: str = ""
    #: The application's own price, from the market data service.
    own_quote: MarketQuote | None = None
    broker_quote: BrokerQuote | None = None
    #: Units of the account's currency for one unit of the instrument's.
    fx_rate: float | None = None
    stats: ReferenceStats = field(default_factory=ReferenceStats)
    moves: SharedMoves = field(default_factory=SharedMoves)
    positions: tuple[PositionState, ...] = ()
    unpriced: tuple[str, ...] = ()
    #: Why a part is missing: "account", "mapping", "own_price", "broker_price", "exchange_rate".
    problems: dict[str, str] = field(default_factory=dict)

    @property
    def bid(self) -> Decimal | None:
        if self.broker_quote is not None:
            return self.broker_quote.bid
        return Decimal(repr(self.own_quote.bid)) if self.own_quote is not None else None

    @property
    def ask(self) -> Decimal | None:
        if self.broker_quote is not None:
            return self.broker_quote.ask
        return Decimal(repr(self.own_quote.ask)) if self.own_quote is not None else None

    @property
    def disagreement(self) -> Decimal | None:
        """How far the broker's price and the application's own are apart, when there are two."""
        if self.broker_quote is None or self.own_quote is None or self.own_quote.mid <= 0:
            return None
        theirs = (self.broker_quote.bid + self.broker_quote.ask) / 2
        ours = Decimal(repr(self.own_quote.mid))
        return abs(theirs / ours - 1)


class FactDesk:
    def __init__(self, market_data: MarketDataService, clock: Callable[[], datetime]) -> None:
        self._md = market_data
        self._clock = clock
        self._desk = PriceDesk(market_data, clock)

    def resolve(self, symbol: str) -> Instrument:
        return self._md.resolve(symbol)

    def picture(self, adapter: BrokerAdapter) -> Picture:
        """Read the account. A broker that cannot be reached raises, because half a picture is worse than none."""
        now = self._clock()
        balances = adapter.balances() if adapter.can(Capability.BALANCES) else None
        lists = adapter.can(Capability.POSITIONS)
        return Picture(now, balances, tuple(adapter.holdings()) if lists else (), lists)

    def value_of(self, holding: BrokerHolding, currency: str, rates: CurrencyConverter) -> float | None:
        """What a holding is worth in the account's currency, without its sign."""
        instrument = find_instrument(holding.symbol) if holding.recognised else None
        try:
            if instrument is not None and instrument.market is MarketClass.FOREX and instrument.base_currency:
                units = float(abs(holding.quantity)) * instrument.contract_size
                return units * rates.rate(instrument.base_currency, currency).rate
            if holding.last_price is None:
                return None
            value = float(abs(holding.quantity) * holding.last_price)
            if instrument is None:
                # Not known here, so the broker's own figures are taken as they are.
                return value
            return value * instrument.contract_size * rates.rate(instrument.quote_currency, currency).rate
        except ApexError:
            return None

    def positions(
        self, picture: Picture, account: BrokerAccountRecord, shocks: dict[str, float]
    ) -> tuple[tuple[PositionState, ...], tuple[str, ...]]:
        """The holdings as the risk authority counts them, and those without a price."""
        rates = self._md.converter(simulated=False)
        found, unpriced = [], []
        for holding in picture.holdings:
            value = self.value_of(holding, account.currency, rates)
            if value is None:
                unpriced.append(holding.symbol)
                continue
            known = find_instrument(holding.symbol) if holding.recognised else None
            found.append(
                PositionState(
                    symbol=holding.symbol,
                    side=OrderSide.BUY if holding.quantity > 0 else OrderSide.SELL,
                    quantity=float(abs(holding.quantity)),
                    market=known.market if known else MarketClass.STOCKS,
                    notional=value,
                    max_leverage=known.max_leverage if known else 1.0,
                    # A holding without a stop is limited by the control for a very bad day, not by the one for stops.
                    risk_to_stop=0.0,
                    base_currency=known.base_currency if known else None,
                    quote_currency=known.quote_currency if known else account.currency,
                    sector=known.sector if known else None,
                    issuer=known.issuer if known else holding.symbol,
                    country=known.country if known else None,
                    one_day_shock=shocks.get(holding.symbol),
                )
            )
        return tuple(found), tuple(dict.fromkeys(unpriced))

    def gather(self, adapter: BrokerAdapter, account: BrokerAccountRecord, instrument: Instrument) -> OrderFacts:
        problems: dict[str, str] = {}
        picture = Picture(self._clock())
        try:
            picture = self.picture(adapter)
        except BrokerSignInError:
            raise
        except BrokerError as exc:
            problems["account"] = exc.message
        symbol, broker_quote = "", None
        try:
            symbol = adapter.symbol_for(instrument)
        except BrokerError as exc:
            problems["mapping"] = exc.message
        if symbol and adapter.can(Capability.QUOTES):
            try:
                broker_quote = adapter.quote(instrument)
            except BrokerSignInError:
                raise
            except BrokerError as exc:
                problems["broker_price"] = exc.message
        own_quote: MarketQuote | None = None
        try:
            own_quote = self._md.get_quote(instrument.symbol, allow_simulated=False)
        except ApexError as exc:
            problems["own_price"] = exc.message
        rate: float | None = None
        try:
            rate = self._md.converter(simulated=False).rate(instrument.quote_currency, account.currency).rate
        except ApexError as exc:
            problems["exchange_rate"] = exc.message
        held = [h.symbol for h in picture.holdings if h.recognised]
        moves = self._desk.shared_moves(instrument, held, simulated=False)
        positions, unpriced = self.positions(picture, account, dict(moves.shocks))
        return OrderFacts(
            instrument=instrument,
            picture=picture,
            broker_symbol=symbol,
            own_quote=own_quote,
            broker_quote=broker_quote,
            fx_rate=rate,
            stats=self._desk.reference(instrument, simulated=False),
            moves=moves,
            positions=positions,
            unpriced=unpriced,
            problems=problems,
        )

    def used_quote(self, facts: OrderFacts, title: str) -> MarketQuote | None:
        """The price an order is judged by: the broker's own when it gives one, otherwise the application's."""
        theirs = facts.broker_quote
        if theirs is None:
            return facts.own_quote
        now, instrument = self._clock(), facts.instrument
        is_open = instrument.calendar.is_open(now)
        age = max(0.0, (now - theirs.time).total_seconds())
        too_old = is_open and age > MAX_QUOTE_AGE_SECONDS
        return MarketQuote(
            instrument=instrument.symbol,
            market=instrument.market,
            bid=float(theirs.bid),
            ask=float(theirs.ask),
            spread=float(theirs.ask - theirs.bid),
            timestamp=theirs.time,
            provider=f"{title} account",
            data_class=DataClass.LIVE if is_open else DataClass.END_OF_DAY,
            last=float(theirs.last),
            currency=instrument.quote_currency,
            retrieved_at=now,
            session_open=is_open,
            is_verified_external=True,
            is_stale=too_old,
            staleness_seconds=age,
            stale_reason=f"the broker's last price is {age:.0f} seconds old" if too_old else None,
        )

    @staticmethod
    def estimate(adapter: BrokerAdapter, ticket: OrderTicket) -> OrderEstimate | None:
        """The broker's own figures for an order, where it gives any. They are for information."""
        if not adapter.can(Capability.PREVIEW):
            return None
        try:
            return adapter.estimate(ticket)
        except BrokerSignInError:
            raise
        except BrokerError:
            return None
