"""The independent risk authority.

Every new position, on paper or at a broker, passes through :meth:`IndependentRiskAuthority.evaluate_order`. It has no
access to agents, strategies, models, or the network. It receives facts, applies the policy, and returns a decision.
An approval carries a signature over the exact order and account, and the paper venue and the order gateway refuse to
act without it, so no other module can open a position by calling them directly.

The rules fail closed. A missing, non-finite, or stale input is a reason to reject, never a reason to skip a
check.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from core.contracts.broker import BrokerOrderRequest
from core.contracts.schemas import (
    DemoOrderRequest,
    MarketClass,
    MarketQuote,
    OrderSide,
    OrderTerms,
    OrderType,
    RiskCheck,
    RiskDecision,
)
from core.contracts.vocabulary import DataClass
from core.exceptions import LiveTradingDisabledError, PermissionDeniedError
from core.money import plain
from services.markets.compliance import effective_support
from services.markets.instruments import Instrument, SupportState
from services.risk.policy import RiskPolicy

APPROVAL_LIFETIME = timedelta(seconds=30)


@dataclass(frozen=True)
class PositionState:
    """One open position or resting order, valued in the account currency."""

    symbol: str
    side: OrderSide
    quantity: float
    market: MarketClass
    notional: float
    max_leverage: float
    #: Money lost if the stop is hit. ``None`` when there is no stop, which counts the whole position.
    risk_to_stop: float | None
    base_currency: str | None = None
    quote_currency: str | None = None
    sector: str | None = None
    #: The company or coin behind the symbol, so that two listings of one share count together.
    issuer: str | None = None
    #: ``False`` for an order that is still waiting to fill. It counts towards the limits all the same.
    filled: bool = True
    unrealized: float = 0.0
    country: str | None = None
    #: A very bad day for it, as a fraction of its price. ``None`` when its history is too short to say.
    one_day_shock: float | None = None


@dataclass(frozen=True)
class RecentOrder:
    symbol: str
    side: OrderSide
    quantity: float
    created_at: datetime
    strategy: str | None = None


@dataclass(frozen=True)
class AccountState:
    """Everything the authority needs to know about the account."""

    currency: str
    equity: float
    peak_equity: float
    day_start_equity: float
    emergency_stop: bool = False
    reconciled: bool = True
    venue_connected: bool = True
    positions: tuple[PositionState, ...] = ()
    recent_orders: tuple[RecentOrder, ...] = ()
    #: Positions that could not be priced. Equity is unknown while there are any.
    unpriced_symbols: tuple[str, ...] = ()
    #: Positions valued with a price that is out of date.
    stale_symbols: tuple[str, ...] = ()
    #: Whether trades already in this account used simulated prices (``True``), real ones (``False``), or both.
    price_kinds: frozenset[bool] = frozenset()
    #: When the account's trading day began, for limits that count a day.
    day_started_at: datetime | None = None
    #: Trades closed today with a loss, one after the other, up to the last one.
    losing_streak: int = 0
    #: Share of the money in all of the person's broker accounts that is at this account's broker.
    broker_share: float | None = None


@dataclass(frozen=True)
class MarketState:
    """Facts about the instrument at the moment of the decision."""

    quote: MarketQuote
    #: Units of account currency per unit of the instrument's quote currency.
    fx_rate: float
    average_daily_quantity: float | None = None
    annual_volatility: float | None = None
    volatility_ratio: float | None = None
    previous_close: float | None = None
    daily_volatility: float | None = None
    #: A very bad day for the instrument, as a fraction of its price.
    one_day_shock: float | None = None
    #: How closely each held symbol moved with this instrument. One that is missing is treated as moving with it.
    correlations: Mapping[str, float] = field(default_factory=dict)


#: Assumed for a very bad day when there is not enough history to measure one.
_ASSUMED_SHOCK = 0.10


@dataclass
class _Report:
    checks: list[RiskCheck] = field(default_factory=list)

    def add(
        self, control: str, passed: bool, detail: str, value: float | None = None, limit: float | None = None
    ) -> bool:
        clean = value if value is not None and math.isfinite(value) else None
        self.checks.append(RiskCheck(control=control, passed=passed, detail=detail, value=clean, limit=limit))
        return passed


#: Controls that can fail for a moment without saying anything about the order itself. A waiting order whose
#: price is reached while only these fail stays waiting.
TEMPORARY_CONTROLS = frozenset({"fresh_data", "account_value", "venue_connection"})


def _account_of(order: OrderTerms) -> dict[str, Any]:
    """Which account an order is for. Anything but a paper order or an order for a named broker account is refused."""
    if isinstance(order, BrokerOrderRequest):
        return {
            "mode": "broker", "account": order.account_id, "product": order.product, "valid": order.time_in_force
        }  # fmt: skip
    if isinstance(order, DemoOrderRequest) and order.account_mode == "demo":
        return {"mode": "demo"}
    raise LiveTradingDisabledError("This order does not name an account it may be used for.")


def expected_entry(order: OrderTerms, quote: MarketQuote) -> float:
    """The price an order is expected to fill at, before slippage."""
    if order.order_type is OrderType.LIMIT and order.limit_price is not None:
        return order.limit_price
    if order.order_type is OrderType.STOP and order.stop_price is not None:
        return order.stop_price
    return quote.ask if order.side is OrderSide.BUY else quote.bid


def order_fingerprint(user_id: str, order: OrderTerms) -> str:
    """Hash of everything that defines an order. Changing any of it, or the account, invalidates the approval."""
    body = {
        "user": user_id,
        "key": order.idempotency_key,
        "instrument": order.instrument.upper(),
        "side": order.side.value,
        "type": order.order_type.value,
        "quantity": repr(float(order.quantity_lots)),
        "limit": order.limit_price,
        "stop": order.stop_price,
        "stop_loss": order.stop_loss,
        "take_profit": order.take_profit,
        **_account_of(order),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


class IndependentRiskAuthority:
    """Deterministic gate in front of the execution venue."""

    def __init__(
        self, policy: RiskPolicy | None = None, *, signing_key: bytes | None = None, jurisdiction: str = "IN"
    ) -> None:
        self.policy = policy or RiskPolicy()
        self.jurisdiction = jurisdiction
        self._key = signing_key or secrets.token_bytes(32)

    # Approval tokens ------------------------------------------------------------------------------------

    def _sign(self, fingerprint: str, expires: datetime) -> str:
        stamp = str(int(expires.timestamp()))
        mac = hmac.new(self._key, f"{fingerprint}:{stamp}".encode(), hashlib.sha256).hexdigest()
        return f"{stamp}.{mac}"

    def verify_approval(
        self, decision: RiskDecision, user_id: str, order: OrderTerms, now: datetime | None = None
    ) -> None:
        """Raise unless ``decision`` is this authority's own, current approval of exactly this order."""
        fingerprint = order_fingerprint(user_id, order)
        token = decision.approval_token or ""
        stamp, _, mac = token.partition(".")
        if not decision.approved or not stamp.isdigit() or not mac:
            raise PermissionDeniedError("The order has no risk approval.")
        expected = hmac.new(self._key, f"{fingerprint}:{stamp}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, expected):
            raise PermissionDeniedError("The risk approval does not match this order.")
        if (now or datetime.now(UTC)).timestamp() > int(stamp):
            raise PermissionDeniedError("The risk approval has expired.")

    # Evaluation -----------------------------------------------------------------------------------------

    def evaluate_order(
        self,
        user_id: str,
        order: OrderTerms,
        instrument: Instrument,
        market: MarketState,
        account: AccountState,
        *,
        limits: RiskPolicy | None = None,
        now: datetime | None = None,
        triggered: bool = False,
    ) -> RiskDecision:
        """Decide on an order.

        ``limits`` is the user's own policy. The stricter of it and the platform policy applies.
        ``triggered`` marks the second check of a resting order at the moment it fills: the signal's age and
        the double-click window were checked when it was placed.
        """
        fingerprint = order_fingerprint(user_id, order)
        policy = self.policy.tightened(limits.as_dict()) if limits is not None else self.policy
        ref = now or datetime.now(UTC)
        report = _Report()

        self._check_inputs(report, order, market, account)
        inputs_ok = all(c.passed for c in report.checks)
        self._check_account(report, policy, account)
        self._check_instrument(report, order, instrument)
        self._check_market(report, policy, order, instrument, market)
        self._check_history(report, market, account)
        if not triggered:
            self._check_timing(report, policy, order, account, ref)
        entry = expected_entry(order, market.quote)
        order_value = risk_amount = 0.0
        if inputs_ok:
            order_value = instrument.notional(order.quantity_lots, entry) * market.fx_rate
            risk_amount = self._check_levels(report, policy, order, instrument, market, account, entry)
            self._check_exposure(report, policy, order, instrument, market, account, order_value, risk_amount)

        reasons = [c.detail for c in report.checks if not c.passed]
        approved = not reasons
        equity = account.equity if math.isfinite(account.equity) and account.equity > 0 else None
        return RiskDecision(
            approved=approved,
            reasons=reasons,
            computed_risk_amount=round(risk_amount, 2),
            computed_risk_pct=round(risk_amount / equity, 6) if equity else 0.0,
            evaluated_at=ref,
            checks=report.checks,
            order_fingerprint=fingerprint,
            approval_token=self._sign(fingerprint, ref + APPROVAL_LIFETIME) if approved else None,
            account_currency=account.currency,
            order_value=round(order_value, 2),
            fx_rate=market.fx_rate if math.isfinite(market.fx_rate) else 0.0,
        )

    @staticmethod
    def _check_inputs(report: _Report, order: OrderTerms, market: MarketState, account: AccountState) -> None:
        quote = market.quote
        needed = {
            "bid": quote.bid,
            "ask": quote.ask,
            "quantity": order.quantity_lots,
            "exchange rate": market.fx_rate,
            "equity": account.equity,
            "peak equity": account.peak_equity,
            "start-of-day equity": account.day_start_equity,
        }
        for name, optional in (
            ("limit price", order.limit_price),
            ("stop price", order.stop_price),
            ("stop-loss", order.stop_loss),
            ("take-profit", order.take_profit),
        ):
            if optional is not None:
                needed[name] = optional
        bad = [n for n, v in needed.items() if not isinstance(v, (int, float)) or not math.isfinite(v)]
        report.add(
            "valid_numbers",
            not bad,
            f"These values are not valid numbers: {', '.join(bad)}." if bad else "All inputs are valid numbers.",
        )
        if not bad:
            ok = quote.bid > 0 and quote.ask >= quote.bid and order.quantity_lots > 0 and market.fx_rate > 0
            report.add("valid_quote", ok, "The quote is usable." if ok else "The quote or quantity is not usable.")

    @staticmethod
    def _check_account(report: _Report, policy: RiskPolicy, account: AccountState) -> None:
        report.add(
            "emergency_stop",
            not account.emergency_stop,
            "The emergency stop is on. No new positions can be opened."
            if account.emergency_stop
            else "The emergency stop is off.",
        )
        report.add(
            "venue_connection",
            account.venue_connected,
            "The trading venue is reachable." if account.venue_connected else "The trading venue is not reachable.",
        )
        report.add(
            "reconciliation",
            account.reconciled,
            "Account records agree."
            if account.reconciled
            else "Account records do not agree with the ledger. Resolve that before trading.",
        )
        if account.unpriced_symbols:
            report.add(
                "account_value",
                False,
                f"Account value is unknown because there is no price for: {', '.join(account.unpriced_symbols)}.",
            )
        elif account.stale_symbols:
            report.add(
                "account_value",
                False,
                f"Account value is uncertain because the price is out of date for: {', '.join(account.stale_symbols)}.",
            )
        report.add(
            "losing_streak",
            account.losing_streak < policy.max_losing_streak,
            f"{account.losing_streak} trades in a row were closed with a loss today; at {policy.max_losing_streak} new "
            "positions wait until tomorrow.",
            float(account.losing_streak),
            float(policy.max_losing_streak),
        )
        if account.broker_share is not None:
            report.add(
                "broker_concentration",
                account.broker_share <= policy.max_broker_share_pct + 1e-9,
                f"{account.broker_share:.0%} of your money at brokers is at this one; the limit is "
                f"{policy.max_broker_share_pct:.0%}.",
                account.broker_share,
                policy.max_broker_share_pct,
            )
        equity = account.equity
        if not (math.isfinite(equity) and equity > 0):
            report.add("equity", False, "Account equity is not positive.")
            return
        day_start = account.day_start_equity
        if math.isfinite(day_start) and day_start > 0:
            loss = max(0.0, (day_start - equity) / day_start)
            report.add(
                "daily_loss",
                loss < policy.max_daily_loss_pct,
                f"Today's loss is {loss:.2%} of the day's starting equity; the limit is "
                f"{policy.max_daily_loss_pct:.2%}.",
                loss,
                policy.max_daily_loss_pct,
            )
        else:
            report.add("daily_loss", False, "The day's starting equity is unknown.")
        peak = max(account.peak_equity, equity) if math.isfinite(account.peak_equity) else float("nan")
        if math.isfinite(peak) and peak > 0:
            drawdown = (peak - equity) / peak
            report.add(
                "drawdown",
                drawdown < policy.max_total_drawdown_pct,
                f"The account is {drawdown:.2%} below its peak; the limit is {policy.max_total_drawdown_pct:.2%}.",
                drawdown,
                policy.max_total_drawdown_pct,
            )
        else:
            report.add("drawdown", False, "The account's peak equity is unknown.")

    def _check_instrument(self, report: _Report, order: OrderTerms, instrument: Instrument) -> None:
        support = effective_support(instrument, self.jurisdiction)
        report.add(
            "instrument_permitted",
            support is SupportState.PAPER,
            f"{instrument.symbol} is available for trading."
            if support is SupportState.PAPER
            else f"{instrument.symbol} is {support.value.replace('_', ' ')}. Orders for it are not accepted.",
        )
        if math.isfinite(order.quantity_lots):
            errors = instrument.quantity_errors(order.quantity_lots)
            report.add("quantity", not errors, " ".join(errors) or "The quantity is valid for this instrument.")
        if order.side is OrderSide.SELL and not instrument.short_selling_allowed:
            report.add(
                "short_selling",
                False,
                f"{instrument.symbol} cannot be sold short. To sell what you hold, close the position.",
            )

    @staticmethod
    def _check_market(
        report: _Report, policy: RiskPolicy, order: OrderTerms, instrument: Instrument, market: MarketState
    ) -> None:
        quote = market.quote
        report.add(
            "fresh_data",
            not quote.is_stale,
            f"The price is not current: {quote.stale_reason or 'it is stale'}."
            if quote.is_stale
            else "The price is current.",
            quote.staleness_seconds,
        )
        mid = (quote.bid + quote.ask) / 2.0
        if math.isfinite(mid) and mid > 0:
            spread = quote.ask - quote.bid
            limit = min(
                policy.max_spread_pct * mid, max(policy.max_spread_multiple * instrument.typical_spread, 0.001 * mid)
            )
            report.add(
                "liquidity_spread",
                spread <= limit + 1e-12,
                f"The spread is {spread / mid:.3%} of the price; the limit is {limit / mid:.3%}.",
                spread / mid,
                limit / mid,
            )
            if market.previous_close is not None and math.isfinite(market.previous_close) and market.previous_close > 0:
                move = abs(mid / market.previous_close - 1.0)
                allowed = policy.max_price_jump_pct
                if market.daily_volatility is not None and market.daily_volatility > 0:
                    allowed = min(allowed, max(0.02, policy.max_price_jump_sigmas * market.daily_volatility))
                report.add(
                    "abnormal_price",
                    move <= allowed,
                    f"The price is {move:.2%} away from the previous close; the limit is {allowed:.2%}.",
                    move,
                    allowed,
                )
        if market.average_daily_quantity is not None and market.average_daily_quantity > 0:
            share = order.quantity_lots / market.average_daily_quantity
            report.add(
                "liquidity_volume",
                share <= policy.max_participation_pct,
                f"The order is {share:.2%} of average daily volume; the limit is {policy.max_participation_pct:.2%}.",
                share,
                policy.max_participation_pct,
            )
        if market.annual_volatility is not None:
            ok = math.isfinite(market.annual_volatility) and market.annual_volatility <= policy.max_annual_volatility
            report.add(
                "volatility",
                ok,
                f"Annualised volatility is {market.annual_volatility:.0%}; the limit is "
                f"{policy.max_annual_volatility:.0%}.",
                market.annual_volatility,
                policy.max_annual_volatility,
            )
        if market.volatility_ratio is not None:
            ok = math.isfinite(market.volatility_ratio) and market.volatility_ratio <= policy.max_volatility_ratio
            report.add(
                "volatility_spike",
                ok,
                f"Recent volatility is {market.volatility_ratio:.1f} times normal; the limit is "
                f"{policy.max_volatility_ratio:.1f}.",
                market.volatility_ratio,
                policy.max_volatility_ratio,
            )

    @staticmethod
    def _check_history(report: _Report, market: MarketState, account: AccountState) -> None:
        known = market.previous_close is not None and market.annual_volatility is not None
        report.add(
            "reference_history",
            known,
            "There is enough daily history to judge prices and volatility."
            if known
            else "There is not enough daily history to check for abnormal prices or volatility.",
        )
        simulated = market.quote.data_class is DataClass.SIMULATED
        mixed = (not simulated) in account.price_kinds
        held, wanted = ("real", "simulated") if simulated else ("simulated", "real")
        report.add(
            "data_consistency",
            not mixed,
            f"This account already holds trades made on {held} prices. Reset it before trading on {wanted} prices, "
            "so the two are never added together."
            if mixed
            else "Every trade in this account uses the same kind of price.",
        )

    @staticmethod
    def _check_timing(
        report: _Report, policy: RiskPolicy, order: OrderTerms, account: AccountState, now: datetime
    ) -> None:
        if order.signal_timestamp is not None:
            if order.signal_timestamp.tzinfo is None:
                report.add("signal_age", False, "The signal time has no time zone.")
            else:
                age = (now - order.signal_timestamp).total_seconds()
                report.add(
                    "signal_age",
                    -60 <= age <= policy.max_signal_age_seconds,
                    f"The signal is {age:.0f} seconds old; the limit is {policy.max_signal_age_seconds}."
                    if age >= -60
                    else "The signal's time is in the future.",
                    age,
                    float(policy.max_signal_age_seconds),
                )
        hour_ago = now - timedelta(hours=1)
        recent = sum(1 for o in account.recent_orders if o.created_at > hour_ago)
        report.add(
            "order_rate",
            recent < policy.max_orders_per_hour,
            f"{recent} orders were placed in the last hour; the limit is {policy.max_orders_per_hour}.",
            float(recent),
            float(policy.max_orders_per_hour),
        )
        if account.day_started_at is not None:
            today = sum(1 for o in account.recent_orders if o.created_at >= account.day_started_at)
            report.add(
                "daily_order_count",
                today < policy.max_orders_per_day,
                f"{today} orders were placed today; the limit is {policy.max_orders_per_day}.",
                float(today),
                float(policy.max_orders_per_day),
            )
        if order.strategy_tag:
            same = sum(1 for o in account.recent_orders if o.strategy == order.strategy_tag and o.created_at > hour_ago)
            report.add(
                "strategy_order_rate",
                same < policy.max_strategy_orders_per_hour,
                f"The strategy '{order.strategy_tag}' placed {same} orders in the last hour; the limit is "
                f"{policy.max_strategy_orders_per_hour}.",
                float(same),
                float(policy.max_strategy_orders_per_hour),
            )
        window = now - timedelta(seconds=policy.duplicate_window_seconds)
        repeated = any(
            o.created_at > window
            and o.symbol == order.instrument.upper()
            and o.side is order.side
            and math.isclose(o.quantity, order.quantity_lots)
            for o in account.recent_orders
        )
        report.add(
            "duplicate_order",
            not repeated,
            f"The same order was placed less than {policy.duplicate_window_seconds} seconds ago."
            if repeated
            else "This is not a repeat of a recent order.",
        )

    @staticmethod
    def _check_levels(
        report: _Report,
        policy: RiskPolicy,
        order: OrderTerms,
        instrument: Instrument,
        market: MarketState,
        account: AccountState,
        entry: float,
    ) -> float:
        """Validate price levels and return the money at risk."""
        buying = order.side is OrderSide.BUY
        quote = market.quote
        if order.order_type is OrderType.LIMIT and order.limit_price is None:
            report.add("order_type", False, "A limit order needs a limit price.")
        if order.order_type is OrderType.STOP:
            if order.stop_price is None:
                report.add("order_type", False, "A stop order needs a stop price.")
            elif (order.stop_price <= quote.ask) if buying else (order.stop_price >= quote.bid):
                report.add("order_type", False, "The market has already passed the stop price.")

        spread = max(0.0, quote.ask - quote.bid)
        if order.stop_loss is None:
            report.add("stop_loss", False, "Every order needs a stop-loss.")
            risk = instrument.notional(order.quantity_lots, entry) * market.fx_rate
        else:
            distance = entry - order.stop_loss if buying else order.stop_loss - entry
            if distance <= 0:
                side = "below" if buying else "above"
                report.add("stop_loss", False, f"The stop-loss must be {side} the entry price of {plain(entry)}.")
                risk = 0.0
            else:
                report.add(
                    "stop_loss",
                    distance >= spread,
                    f"The stop-loss is {plain(distance)} from the entry."
                    if distance >= spread
                    else "The stop-loss is closer than the spread, so it would be hit at once.",
                    distance,
                    spread,
                )
                risk = distance * order.quantity_lots * instrument.contract_size * market.fx_rate
        if order.take_profit is not None:
            gain = order.take_profit - entry if buying else entry - order.take_profit
            side = "above" if buying else "below"
            report.add(
                "take_profit",
                gain > 0,
                "The take-profit is on the right side of the entry."
                if gain > 0
                else f"The take-profit must be {side} the entry price of {plain(entry)}.",
            )
        if account.equity > 0:
            share = risk / account.equity
            report.add(
                "risk_per_trade",
                share <= policy.max_risk_per_trade_pct + 1e-12,
                f"This trade risks {share:.2%} of equity; the limit is {policy.max_risk_per_trade_pct:.2%}.",
                share,
                policy.max_risk_per_trade_pct,
            )
            open_risk = sum(p.risk_to_stop if p.risk_to_stop is not None else p.notional for p in account.positions)
            total = (open_risk + risk) / account.equity
            report.add(
                "total_open_risk",
                total <= policy.max_open_risk_pct + 1e-12,
                f"All open trades together would risk {total:.2%} of equity; the limit is "
                f"{policy.max_open_risk_pct:.2%}.",
                total,
                policy.max_open_risk_pct,
            )
        return risk

    def _check_exposure(
        self,
        report: _Report,
        policy: RiskPolicy,
        order: OrderTerms,
        instrument: Instrument,
        market: MarketState,
        account: AccountState,
        order_value: float,
        risk_amount: float,
    ) -> None:
        equity = account.equity
        if equity <= 0:
            return
        positions = account.positions
        count = len(positions)
        report.add(
            "open_positions",
            count < policy.max_open_positions,
            f"{count} positions and orders are open; the limit is {policy.max_open_positions}.",
            float(count),
            float(policy.max_open_positions),
        )
        multiple = order_value / equity
        report.add(
            "order_value",
            multiple <= policy.max_order_value_multiple,
            f"The order is worth {multiple:.2f} times equity; the limit is {policy.max_order_value_multiple:g}.",
            multiple,
            policy.max_order_value_multiple,
        )
        gross = (sum(p.notional for p in positions) + order_value) / equity
        report.add(
            "portfolio_exposure",
            gross <= policy.max_gross_exposure_multiple,
            f"Total exposure would be {gross:.2f} times equity; the limit is {policy.max_gross_exposure_multiple:g}.",
            gross,
            policy.max_gross_exposure_multiple,
        )
        margin = sum(p.notional / max(p.max_leverage, 1e-9) for p in positions)
        margin += order_value / max(instrument.max_leverage, 1e-9)
        use = margin / equity
        report.add(
            "margin",
            use <= policy.max_margin_use_pct,
            f"Margin in use would be {use:.1%} of equity; the limit is {policy.max_margin_use_pct:.0%}. "
            f"{instrument.symbol} allows {instrument.max_leverage:g}x.",
            use,
            policy.max_margin_use_pct,
        )
        if instrument.max_leverage <= 2.0:
            same = sum(p.notional for p in positions if (p.issuer or p.symbol) == instrument.issuer) + order_value
            share = same / equity
            report.add(
                "concentration",
                share <= policy.max_symbol_exposure_pct,
                f"{instrument.issuer} would be {share:.1%} of equity; the limit is "
                f"{policy.max_symbol_exposure_pct:.0%}.",
                share,
                policy.max_symbol_exposure_pct,
            )
            if instrument.sector:
                sector = sum(p.notional for p in positions if p.sector == instrument.sector) + order_value
                share = sector / equity
                report.add(
                    "sector_concentration",
                    share <= policy.max_sector_exposure_pct,
                    f"{instrument.sector} would be {share:.1%} of equity; the limit is "
                    f"{policy.max_sector_exposure_pct:.0%}.",
                    share,
                    policy.max_sector_exposure_pct,
                )
            self._check_shared_risk(report, policy, order, instrument, market, account, order_value)
        shock = market.one_day_shock if market.one_day_shock is not None else _ASSUMED_SHOCK
        gap = order_value * shock + sum(
            p.notional * (p.one_day_shock if p.one_day_shock is not None else _ASSUMED_SHOCK) for p in positions
        )
        report.add(
            "gap_loss",
            gap / equity <= policy.max_gap_loss_pct,
            f"One very bad day in everything held, past every stop, would cost about {gap / equity:.1%} of equity; "
            f"the limit is {policy.max_gap_loss_pct:.0%}.",
            gap / equity,
            policy.max_gap_loss_pct,
        )
        if instrument.market is MarketClass.FOREX:
            lots = sum(p.quantity for p in positions if p.market is MarketClass.FOREX) + order.quantity_lots
            report.add(
                "currency_lots",
                lots <= policy.max_total_exposure_lots + 1e-9,
                f"Currency positions would total {lots:.2f} lots; the limit is {policy.max_total_exposure_lots:g}.",
                lots,
                policy.max_total_exposure_lots,
            )
            for currency in (instrument.base_currency, instrument.quote_currency):
                sharing = sum(
                    1
                    for p in positions
                    if p.market is MarketClass.FOREX and currency in (p.base_currency, p.quote_currency)
                )
                report.add(
                    "currency_concentration",
                    sharing < policy.max_same_currency_positions,
                    f"{sharing} open currency positions already involve {currency}; the limit is "
                    f"{policy.max_same_currency_positions}.",
                    float(sharing),
                    float(policy.max_same_currency_positions),
                )

    def _check_shared_risk(
        self,
        report: _Report,
        policy: RiskPolicy,
        order: OrderTerms,
        instrument: Instrument,
        market: MarketState,
        account: AccountState,
        order_value: float,
    ) -> None:
        """Limits on holdings that would fall for the same reason: one country, one currency, one common movement.

        They cover shares, funds, and coins. Currency pairs have their own limits, because their full value is not at
        risk.
        """
        equity = account.equity
        held = [p for p in account.positions if p.max_leverage <= 2.0]
        if instrument.country is not None and instrument.country != self.jurisdiction:
            share = (sum(p.notional for p in held if p.country == instrument.country) + order_value) / equity
            report.add(
                "country_concentration",
                share <= policy.max_country_exposure_pct,
                f"Holdings listed in {instrument.country} would be {share:.1%} of equity; the limit for one country "
                f"abroad is {policy.max_country_exposure_pct:.0%}.",
                share,
                policy.max_country_exposure_pct,
            )
        if instrument.quote_currency != account.currency:
            foreign = sum(p.notional for p in held if p.quote_currency not in (None, account.currency)) + order_value
            share = foreign / equity
            report.add(
                "foreign_currency",
                share <= policy.max_foreign_currency_pct,
                f"Holdings priced in other currencies than {account.currency} would be {share:.1%} of equity; the "
                f"limit is {policy.max_foreign_currency_pct:.0%}.",
                share,
                policy.max_foreign_currency_pct,
            )
        together = [p for p in held if self._moves_with(p, order.side, instrument, market, policy)]
        if together:
            share = (sum(p.notional for p in together) + order_value) / equity
            names = ", ".join(dict.fromkeys(p.symbol for p in together))
            report.add(
                "correlated_exposure",
                share <= policy.max_correlated_exposure_pct,
                f"{instrument.symbol} has moved together with {names}. As one bet they would be {share:.1%} of "
                f"equity; the limit is {policy.max_correlated_exposure_pct:.0%}.",
                share,
                policy.max_correlated_exposure_pct,
            )

    @staticmethod
    def _moves_with(
        position: PositionState, side: OrderSide, instrument: Instrument, market: MarketState, policy: RiskPolicy
    ) -> bool:
        """Whether a holding would gain and lose along with the new one. Unknown counts as yes."""
        if (position.issuer or position.symbol) == instrument.issuer:
            return position.side is side
        known = market.correlations.get(position.symbol)
        if known is None:
            return position.side is side
        return (known if position.side is side else -known) >= policy.correlation_threshold
