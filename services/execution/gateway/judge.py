"""Every check an order has to pass before it may go to a broker.

The checks answer four questions: who is asking and for which account, is this exactly the order that was meant, does
it stay within the limits, and is the account's state known. All of them run every time, twice for each order: when it
is prepared, and again at the moment it is confirmed, with fresh facts. One that cannot be answered fails.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from core.configuration.settings import Settings
from core.contracts.broker import (
    AccountMode,
    BrokerOrderRequest,
    Capability,
    OrderTicket,
    Product,
    TimeInForce,
)
from core.contracts.schemas import MarketClass, MarketQuote, OrderSide, OrderType, RiskDecision
from core.contracts.vocabulary import DataClass, source_name
from core.money import plain
from infrastructure.database.models import BrokerAccountRecord, OrderIntentRecord
from services.brokers.accounts import CONNECTED
from services.brokers.adapter import BrokerAdapter
from services.execution.costs import Product as CostProduct
from services.execution.costs import trading_costs
from services.execution.gateway.authorizations import LiveAuthorizations
from services.execution.gateway.checks import Group, Report
from services.execution.gateway.facts import MAX_DISAGREEMENT, FactDesk, OrderFacts
from services.execution.gateway.pricing import PricePlan, on_tick, plan_price, price_problems
from services.execution.gateway.standing import Standing
from services.execution.gateway.switches import KillSwitches
from services.market_data.service import MarketDataService
from services.markets.compliance import live_route
from services.markets.instruments import Instrument
from services.risk.authority import IndependentRiskAuthority, MarketState
from services.risk.policy import RiskPolicy


@dataclass(frozen=True)
class Wanted:
    """An order on its way through the gateway."""

    user_id: str
    account_id: str
    instrument: Instrument
    side: OrderSide
    #: What the person asked for. A market order still leaves with a limit.
    asked_type: OrderType
    quantity: Decimal
    limit: Decimal | None
    trigger: Decimal | None
    stop_loss: Decimal | None
    take_profit: Decimal | None
    product: Product
    time_in_force: TimeInForce
    key: str
    strategy_tag: str | None = None
    signal_timestamp: datetime | None = None
    analysis_id: str | None = None
    order_id: str = ""
    #: The part of the quantity that has filled already, when an open order is changed.
    filled: Decimal = Decimal(0)

    def terms(self, plan: PricePlan) -> BrokerOrderRequest:
        """Exactly what would be sent, in the form that the risk authority signs."""
        return BrokerOrderRequest(
            instrument=self.instrument.symbol,
            side=self.side,
            quantity_lots=float(self.quantity),
            order_type=plan.order_type,
            limit_price=float(plan.limit),
            stop_price=float(plan.trigger) if plan.trigger is not None else None,
            stop_loss=float(self.stop_loss) if self.stop_loss is not None else None,
            take_profit=float(self.take_profit) if self.take_profit is not None else None,
            signal_timestamp=self.signal_timestamp,
            idempotency_key=self.key,
            analysis_id=self.analysis_id,
            strategy_tag=self.strategy_tag,
            account_id=self.account_id,
            product=self.product,
            time_in_force=self.time_in_force,
        )

    def ticket(self, plan: PricePlan, broker_symbol: str, client_ref: str, *, attach: bool) -> OrderTicket:
        return OrderTicket(
            client_ref=client_ref,
            symbol=self.instrument.symbol,
            broker_symbol=broker_symbol,
            side=self.side,
            quantity=self.quantity,
            order_type=plan.order_type,
            limit_price=plan.limit,
            trigger_price=plan.trigger,
            time_in_force=self.time_in_force,
            product=self.product,
            stop_loss=self.stop_loss if attach else None,
            take_profit=self.take_profit if attach else None,
        )


@dataclass
class Verdict:
    report: Report = field(default_factory=Report)
    plan: PricePlan | None = None
    decision: RiskDecision | None = None
    mode: AccountMode = AccountMode.PRACTICE
    authorization_id: str | None = None
    #: The order only makes a position smaller.
    reduces: bool = False
    #: Value at the price sent, in the instrument's currency and in the account's.
    value: Decimal | None = None
    account_value: Decimal | None = None
    preview: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.report.failed


class Judge:
    def __init__(
        self,
        settings: Settings,
        clock: Callable[[], datetime],
        market_data: MarketDataService,
        authority: IndependentRiskAuthority,
        authorizations: LiveAuthorizations,
        switches: KillSwitches,
        desk: FactDesk,
        standing: Standing,
        strategy_ready: Callable[[Session, str, str, str], tuple[bool, str]],
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._md = market_data
        self._authority = authority
        self._authorizations = authorizations
        self._switches = switches
        self._desk = desk
        self._standing = standing
        self._strategy_ready = strategy_ready

    def judge(
        self,
        db: Session,
        account: BrokerAccountRecord,
        wanted: Wanted,
        facts: OrderFacts,
        adapter: BrokerAdapter,
        limits: RiskPolicy,
        *,
        shown: PricePlan | None = None,
        changing: bool = False,
    ) -> Verdict:
        """Check an order. ``shown`` is the price the person has already seen, when the order is being confirmed."""
        verdict = Verdict()
        quote = self._desk.used_quote(facts, adapter.title)
        self._identity(db, verdict, account, wanted, facts)
        self._plan(verdict, wanted, facts, shown)
        self._integrity(db, verdict, account, wanted, facts, adapter, quote, limits, changing)
        self._value(verdict, wanted, facts)
        self._bounds(db, verdict, account, wanted)
        self._strategy(db, verdict, wanted)
        self._risk(db, verdict, account, wanted, facts, quote, limits, adapter)
        self._execution(db, verdict, account, wanted, facts)
        self._preview(verdict, account, wanted, facts, adapter, quote)
        return verdict

    # A. Who is asking, and may this account trade? --------------------------------------------------------

    def _identity(
        self, db: Session, verdict: Verdict, account: BrokerAccountRecord, wanted: Wanted, facts: OrderFacts
    ) -> None:
        report = verdict.report
        verdict.mode = mode = self._authorizations.mode(db, account)
        problem = facts.problems.get("account", "")
        report.add(
            Group.IDENTITY, "ACCOUNT_CONNECTED", account.status == CONNECTED and not problem,
            "The broker accepted the sign-in a moment ago.",
            problem or account.status_detail or "Sign in to the broker.",
        )  # fmt: skip
        report.add(
            Group.IDENTITY, "MODE_VERIFIED", account.verified_at is not None and bool(account.verified_by),
            f"The broker itself showed that this is a {account.environment} account. {account.verified_by}".strip(),
            "The broker has not shown yet which kind of account this is.",
        )  # fmt: skip
        report.add(
            Group.IDENTITY, "ACCOUNT_ACTIVE", bool(account.profile_json.get("active")),
            "The broker says that the account is active.", "The broker says that the account is not active.",
        )  # fmt: skip
        authorization = self._authorizations.current(db, account)
        verdict.authorization_id = authorization.id if authorization is not None else None
        allowed = mode in (AccountMode.PRACTICE, AccountMode.LIVE_TRADING)
        report.add(
            Group.IDENTITY, "MODE_ALLOWS_ORDERS", allowed,
            "This is a practice account. No real money is used."
            if mode is AccountMode.PRACTICE
            else "You have given permission to trade real money in this account, and it is still valid.",
            "This is a real account in read-only mode. Orders need your permission, given on the Brokers page.",
        )  # fmt: skip
        if mode is not AccountMode.PRACTICE:
            route = live_route(wanted.instrument, account.broker, self._authority.jurisdiction)
            report.add(Group.IDENTITY, "ROUTE_ELIGIBLE", route.permitted, route.reason)

    def _bounds(self, db: Session, verdict: Verdict, account: BrokerAccountRecord, wanted: Wanted) -> None:
        authorization = self._authorizations.current(db, account)
        if authorization is None:
            return
        if verdict.account_value is None:
            verdict.report.add(Group.IDENTITY, "AUTHORIZATION_BOUNDS", False, "", "The order's value is not known.")
            return
        found = self._authorizations.violations(
            db, authorization, symbol=wanted.instrument.symbol, side=wanted.side, quantity=wanted.quantity,
            value=verdict.account_value, day_start=self._standing.day_start(account), exclude=wanted.order_id,
        )  # fmt: skip
        verdict.report.add(
            Group.IDENTITY, "AUTHORIZATION_BOUNDS", not found, "The order is within the permission that you gave.",
            " ".join(found),
        )  # fmt: skip

    def _strategy(self, db: Session, verdict: Verdict, wanted: Wanted) -> None:
        """Real money follows a named strategy only after its paper trial. Closing a position is always allowed."""
        if not wanted.strategy_tag or verdict.mode is AccountMode.PRACTICE or verdict.reduces:
            return
        passed, reason = self._strategy_ready(db, wanted.user_id, wanted.strategy_tag, wanted.instrument.symbol)
        verdict.report.add(Group.IDENTITY, "STRATEGY_PROVEN", passed, reason, reason)

    # B. Is this the order that was meant, at a sensible price? --------------------------------------------

    @staticmethod
    def _plan(verdict: Verdict, wanted: Wanted, facts: OrderFacts, shown: PricePlan | None) -> None:
        """Work out the price that would be sent."""
        if shown is not None:
            verdict.plan = shown
        elif facts.bid is not None and facts.ask is not None and 0 < facts.bid <= facts.ask:
            theirs = facts.broker_quote
            verdict.plan = plan_price(
                wanted.instrument, wanted.side, wanted.asked_type, bid=facts.bid, ask=facts.ask, limit=wanted.limit,
                trigger=wanted.trigger, lower=theirs.lower_limit if theirs else None,
                upper=theirs.upper_limit if theirs else None,
            )  # fmt: skip

    def _closable(self, db: Session, wanted: Wanted, facts: OrderFacts) -> Decimal:
        """How much of the holding on the other side is not already covered by a waiting order."""
        held = facts.picture.quantities.get(wanted.instrument.symbol, Decimal(0))
        other_side = held if wanted.side is OrderSide.SELL else -held
        if other_side <= 0:
            return Decimal(0)
        waiting = sum(
            (
                order.quantity - order.filled_quantity
                for order in self._standing.waiting(db, wanted.account_id, wanted.order_id)
                if order.instrument == wanted.instrument.symbol and order.side == wanted.side.value
            ),
            Decimal(0),
        )
        return max(Decimal(0), other_side - waiting)

    def _integrity(
        self,
        db: Session,
        verdict: Verdict,
        account: BrokerAccountRecord,
        wanted: Wanted,
        facts: OrderFacts,
        adapter: BrokerAdapter,
        quote: MarketQuote | None,
        limits: RiskPolicy,
        changing: bool,
    ) -> None:
        report, instrument, plan = verdict.report, wanted.instrument, verdict.plan
        live = verdict.mode is not AccountMode.PRACTICE
        now = self._clock()

        def add(code: str, passed: bool, good: str, bad: str = "") -> None:
            report.add(Group.INTEGRITY, code, passed, good, bad)

        add(
            "INSTRUMENT_MAPPED", bool(facts.broker_symbol),
            f"{adapter.title} knows {instrument.symbol} as {facts.broker_symbol}.", facts.problems.get("mapping", ""),
        )  # fmt: skip
        closable = self._closable(db, wanted, facts)
        rest = wanted.quantity - wanted.filled
        verdict.reduces = closable > 0 and rest <= closable
        self._direction(verdict, wanted, facts, adapter, closable, rest)

        conditions = adapter.terms_error(wanted.product, wanted.time_in_force)
        if not conditions and verdict.reduces and (wanted.stop_loss is not None or wanted.take_profit is not None):
            conditions = "An order that closes a position has no stop-loss or target of its own. Leave them empty."
        add("ORDER_TYPE_SUPPORTED", not conditions, f"{adapter.title} takes this kind of order.", conditions)
        wrong = instrument.quantity_errors(float(wanted.quantity))
        if not wrong and (objection := adapter.quantity_error(instrument, wanted.quantity)):
            wrong = [objection]
        if wanted.filled > 0 and rest <= 0:
            wrong.append(f"{wanted.filled:f} have filled already, so the new quantity must be higher than that.")
        add("QUANTITY_VALID", not wrong, "The quantity is valid for this instrument.", " ".join(wrong))

        prices = {
            "limit": plan.limit if plan else wanted.limit, "stop price": wanted.trigger, "stop-loss": wanted.stop_loss,
            "target": wanted.take_profit,
        }  # fmt: skip
        off = [name for name, price in prices.items() if price is not None and not on_tick(instrument, price)]
        add(
            "PRICE_ON_TICK", not off, "Every price is a step that the exchange accepts.",
            f"These prices are not a step that the exchange accepts: {', '.join(off)}.",
        )  # fmt: skip

        is_open = instrument.calendar.is_open(now)
        opens = None if is_open else instrument.calendar.next_open(now)
        add(
            "SESSION_OPEN", is_open, "The market is open.",
            "The market is closed." + (f" It opens on {opens:%d %B at %H:%M} UTC." if opens else ""),
        )  # fmt: skip

        missing = facts.problems.get("broker_price") or facts.problems.get("own_price") or "There is no price."
        fresh = quote is not None and not quote.is_stale
        reason = quote.stale_reason if quote is not None else missing
        add("PRICE_FRESH", fresh, "The price is current.", f"The price cannot be used: {reason or 'it is out of date'}")
        accepted = (DataClass.LIVE,) if live else (DataClass.LIVE, DataClass.DELAYED)
        entitled = quote is not None and quote.data_class in accepted
        source = source_name(quote.provider) if quote is not None else ""
        add(
            "PRICE_ENTITLED", entitled, f"The price is {'live' if live else 'recent'} and comes from {source}.",
            f"Orders need a live price that you are entitled to. The price at hand is "
            f"{quote.data_class.value.replace('_', ' ') if quote is not None else 'missing'}.",
        )  # fmt: skip
        self._agreement(verdict, facts)

        if plan is not None and facts.bid is not None and facts.ask is not None:
            found = price_problems(instrument, wanted.side, plan, bid=facts.bid, ask=facts.ask)
            if wanted.asked_type is OrderType.MARKET and not found:
                passed_by = facts.ask > plan.limit if wanted.side is OrderSide.BUY else facts.bid < plan.limit
                if passed_by:
                    found.append("The price has moved past the limit that you saw. Check the order again.")
            add("PRICE_COLLAR", not found, f"The limit of {plan.limit:f} is close to the market.", " ".join(found))
            theirs = facts.broker_quote
            if theirs is not None and (theirs.lower_limit is not None or theirs.upper_limit is not None):
                low, high = theirs.lower_limit or Decimal(0), theirs.upper_limit
                inside = plan.limit >= low and (high is None or plan.limit <= high)
                add(
                    "CIRCUIT_LIMITS", inside, "The limit is within the exchange's price band for today.",
                    f"The exchange accepts prices from {low:f} to {high:f} today." if high is not None else
                    f"The exchange accepts prices from {low:f} today.",
                )  # fmt: skip
        else:
            add("PRICE_COLLAR", False, "", "There is no usable price to compare the order with.")

        if not changing:
            window = timedelta(seconds=limits.duplicate_window_seconds)
            twin = any(
                o.symbol == instrument.symbol and o.side is wanted.side and o.created_at > now - window
                and o.quantity == float(wanted.quantity)
                for o in self._standing.recent(db, account, wanted.order_id)
            )  # fmt: skip
            add(
                "NOT_A_DUPLICATE", not twin, "This is not a repeat of a recent order.",
                f"The same order was sent less than {limits.duplicate_window_seconds} seconds ago.",
            )  # fmt: skip

    @staticmethod
    def _direction(
        verdict: Verdict, wanted: Wanted, facts: OrderFacts, adapter: BrokerAdapter, closable: Decimal, rest: Decimal
    ) -> None:
        """Selling what is not there, and turning a position round in one order, are both refused."""
        symbol = wanted.instrument.symbol
        held = facts.picture.quantities.get(symbol, Decimal(0))
        problem = ""
        opposite = held > 0 if wanted.side is OrderSide.SELL else held < 0
        if opposite and rest > closable:
            what = "sell" if wanted.side is OrderSide.SELL else "buy back"
            problem = (
                f"You hold {plain(float(abs(held)))} of {symbol}, and {plain(float(closable))} of that is not covered "
                f"by another order. You can {what} at most {plain(float(closable))} in one order."
            )
        elif wanted.side is OrderSide.SELL and held <= 0:
            if not facts.picture.lists_holdings:
                problem = f"{adapter.title} cannot show what this account holds, so a sale cannot be checked."
            elif not adapter.can(Capability.SHORT_SALES) or not wanted.instrument.short_selling_allowed:
                problem = f"You do not hold {symbol}, and selling it short is not possible here."
        good = "The order makes a position smaller." if verdict.reduces else "The order opens or adds to a position."
        verdict.report.add(Group.INTEGRITY, "HOLDINGS_COVER_SALE", not problem, good, problem)

    @staticmethod
    def _agreement(verdict: Verdict, facts: OrderFacts) -> None:
        apart, own = facts.disagreement, facts.own_quote
        current = own is not None and not own.is_stale and own.data_class in (DataClass.LIVE, DataClass.DELAYED)
        if apart is None or own is None or not current:
            verdict.report.add(
                Group.INTEGRITY, "PRICE_AGREES", facts.bid is not None,
                "There is one current source for this price, so there is nothing to compare it with.",
                "There is no price.",
            )  # fmt: skip
            return
        verdict.report.add(
            Group.INTEGRITY, "PRICE_AGREES", apart <= MAX_DISAGREEMENT,
            f"The broker and {source_name(own.provider)} agree on the price to {apart:.2%}.",
            f"The broker and {source_name(own.provider)} disagree on the price by {apart:.2%}. The most allowed is "
            f"{MAX_DISAGREEMENT:.1%}.",
        )  # fmt: skip

    # C. Does it stay within the limits? -------------------------------------------------------------------

    @staticmethod
    def _value(verdict: Verdict, wanted: Wanted, facts: OrderFacts) -> None:
        if verdict.plan is None:
            return
        verdict.value = wanted.quantity * Decimal(repr(wanted.instrument.contract_size)) * verdict.plan.limit
        if facts.fx_rate is not None:
            verdict.account_value = (verdict.value * Decimal(repr(facts.fx_rate))).quantize(Decimal("0.01"))

    def _risk(
        self,
        db: Session,
        verdict: Verdict,
        account: BrokerAccountRecord,
        wanted: Wanted,
        facts: OrderFacts,
        quote: MarketQuote | None,
        limits: RiskPolicy,
        adapter: BrokerAdapter,
    ) -> None:
        report = verdict.report
        if verdict.reduces:
            report.add(
                Group.RISK, "ONLY_REDUCES", True,
                "The order only makes a position smaller, so the limits on new risk do not stand in its way.",
            )  # fmt: skip
            return
        if verdict.plan is None or quote is None or facts.fx_rate is None:
            missing = facts.problems.get("exchange_rate") or "There is no usable price."
            report.add(Group.RISK, "RISK_CAN_BE_MEASURED", False, "", f"The risk cannot be measured. {missing}")
            return
        stops = self._switches.active(db, wanted.user_id, account_id=account.id, strategy=wanted.strategy_tag)
        rates = self._md.converter(simulated=False)
        state = self._standing.state(db, account, facts, rates, stopped=bool(stops), exclude=wanted.order_id)
        market = MarketState(
            quote=quote,
            fx_rate=facts.fx_rate,
            average_daily_quantity=facts.stats.average_daily_quantity,
            annual_volatility=facts.stats.annual_volatility,
            volatility_ratio=facts.stats.volatility_ratio,
            previous_close=facts.stats.previous_close,
            daily_volatility=facts.stats.daily_volatility,
            one_day_shock=facts.stats.one_day_shock,
            correlations=facts.moves.correlations,
        )
        verdict.decision = self._authority.evaluate_order(
            wanted.user_id, wanted.terms(verdict.plan), wanted.instrument, market, state, limits=limits,
            now=self._clock(),
        )  # fmt: skip
        report.add_risk(verdict.decision.checks)
        self._money(verdict, account, wanted, facts, adapter)

    @staticmethod
    def _money(
        verdict: Verdict, account: BrokerAccountRecord, wanted: Wanted, facts: OrderFacts, adapter: BrokerAdapter
    ) -> None:
        balances = facts.picture.balances
        if balances is None:
            verdict.report.add(
                Group.RISK, "ENOUGH_MONEY", True,
                f"{adapter.title} gives this sandbox no balance, so the limits use the paper account's starting money.",
            )  # fmt: skip
            return
        needed = verdict.account_value or Decimal(0)
        if wanted.instrument.market is MarketClass.FOREX:
            needed = needed / Decimal(repr(wanted.instrument.max_leverage))
        verdict.report.add(
            Group.RISK, "ENOUGH_MONEY", needed <= balances.available,
            f"The order needs {needed:,.2f} {account.currency}, and {balances.available:,.2f} is free.",
            f"The order needs {needed:,.2f} {account.currency}, but only {balances.available:,.2f} is free.",
        )  # fmt: skip

    # D. Is the account's state known? ---------------------------------------------------------------------

    def _execution(
        self, db: Session, verdict: Verdict, account: BrokerAccountRecord, wanted: Wanted, facts: OrderFacts
    ) -> None:
        report = verdict.report
        stops = self._switches.active(db, wanted.user_id, account_id=account.id, strategy=wanted.strategy_tag)
        report.add(
            Group.EXECUTION, "EMERGENCY_STOP", not stops or verdict.reduces,
            "No emergency stop is on." if not stops else "An emergency stop is on, but closing a position is allowed.",
            " ".join(stop.describes for stop in stops),
        )  # fmt: skip
        unclear = [
            order
            for order in self._standing.waiting(db, account.id, wanted.order_id)
            if order.state in ("sending", "uncertain")
        ]
        report.add(
            Group.EXECUTION, "NOTHING_UNRESOLVED", not unclear, "Every earlier order has a clear answer.",
            "It is not known yet whether an earlier order reached the broker. New orders wait until that is clear.",
        )  # fmt: skip
        synced = account.last_synced_at is not None
        report.add(
            Group.EXECUTION, "RECORDS_AGREE", synced and account.reconciled,
            "The application's records agree with the broker's.",
            " ".join(account.differences_json) or "The account has not been compared with the broker's record yet.",
        )  # fmt: skip

    # What the person is shown -----------------------------------------------------------------------------

    def _preview(
        self,
        verdict: Verdict,
        account: BrokerAccountRecord,
        wanted: Wanted,
        facts: OrderFacts,
        adapter: BrokerAdapter,
        quote: MarketQuote | None,
    ) -> None:
        symbol, decision = wanted.instrument.symbol, verdict.decision
        average = facts.picture.average_price(symbol)
        attached = adapter.can(Capability.ATTACHED_STOPS)
        protection = None
        if wanted.stop_loss is not None and not verdict.reduces:
            protection = "attached" if attached else "not_attached"
        verdict.preview = {
            "asked_type": wanted.asked_type.value,
            "price": {
                "bid": quote.bid, "ask": quote.ask, "source": quote.provider, "at": quote.timestamp.isoformat(),
                "data_class": quote.data_class.value,
            } if quote is not None else None,
            "held": format(facts.picture.quantities.get(symbol, Decimal(0)), "f"),
            "held_average": format(average, "f") if average is not None else None,
            "risk_amount": decision.computed_risk_amount if decision is not None else 0.0,
            "risk_pct": decision.computed_risk_pct if decision is not None else 0.0,
            "protection": protection,
            "currency": wanted.instrument.quote_currency,
            "account_currency": account.currency,
            "charges": self._charges(verdict, wanted),
        }  # fmt: skip

    @staticmethod
    def _charges(verdict: Verdict, wanted: Wanted) -> dict[str, Any] | None:
        if verdict.plan is None:
            return None
        product = CostProduct.INTRADAY if wanted.product == "intraday" else CostProduct.DELIVERY
        cost = trading_costs(
            wanted.instrument, wanted.side, float(wanted.quantity), float(verdict.plan.limit), product=product
        )
        return {"total": cost.total, "currency": cost.currency, "source": "estimated here from published rates"}


def wanted_from(order: OrderIntentRecord, instrument: Instrument) -> Wanted:
    """The stored order, as it was shown to the person."""
    asked = order.request_json
    stamp = asked.get("signal_timestamp")
    return Wanted(
        user_id=order.user_id,
        account_id=order.account_id,
        instrument=instrument,
        side=OrderSide(order.side),
        asked_type=OrderType(asked["order_type"]),
        quantity=order.quantity,
        limit=order.limit_price,
        trigger=order.trigger_price,
        stop_loss=order.stop_loss,
        take_profit=order.take_profit,
        product="intraday" if order.product == "intraday" else "delivery",
        time_in_force="GTC" if order.time_in_force == "GTC" else "DAY",
        key=order.idempotency_key,
        strategy_tag=order.strategy_tag,
        signal_timestamp=datetime.fromisoformat(stamp) if stamp else None,
        analysis_id=asked.get("analysis_id"),
        order_id=order.id,
        filled=order.filled_quantity,
    )
