"""Independent deterministic Risk Authority — cannot be overridden by AI recommendations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from adapters.forex.registry import FOREX_INSTRUMENTS
from core.contracts.schemas import DemoOrderRequest, MarketQuote, RiskDecision
from core.exceptions import LiveTradingDisabledError


@dataclass(frozen=True)
class RiskPolicy:
    max_risk_per_trade_pct: float = 0.02  # 2% max risk per trade
    max_daily_loss_pct: float = 0.05  # 5% max daily loss
    max_total_exposure_lots: float = 5.0  # 5 standard lots max total exposure
    max_open_positions: int = 5
    max_signal_age_seconds: int = 300
    allowed_instruments: frozenset[str] = frozenset(FOREX_INSTRUMENTS.keys())


class IndependentRiskAuthority:
    """Deterministic risk gatekeeper that evaluates every demo order before execution."""

    def __init__(self, policy: RiskPolicy | None = None) -> None:
        self.policy = policy or RiskPolicy()

    def evaluate_order(
        self,
        order: DemoOrderRequest,
        quote: MarketQuote,
        *,
        account_equity: float,
        daily_realized_pnl: float,
        open_positions_count: int,
        current_exposure_lots: float,
        emergency_stop_active: bool,
        is_duplicate_key: bool,
        now: datetime | None = None,
    ) -> RiskDecision:
        ref = now or datetime.now(UTC)

        # Immutable real-money execution lock
        if order.account_mode != "demo":
            raise LiveTradingDisabledError()

        reasons: list[str] = []

        if emergency_stop_active:
            reasons.append("Emergency kill switch is ACTIVE; all demo execution is halted.")

        if is_duplicate_key:
            reasons.append(f"Duplicate order prevented for idempotency_key '{order.idempotency_key}'.")

        sym = order.instrument.upper()
        if sym not in self.policy.allowed_instruments:
            reasons.append(f"Instrument '{sym}' is restricted; not in validated Forex allowlist.")

        if quote.is_stale:
            reasons.append(f"Market quote for {sym} is stale ({quote.staleness_seconds}s); execution blocked.")

        if order.signal_timestamp is not None:
            sig_age = (ref - order.signal_timestamp).total_seconds()
            if sig_age > self.policy.max_signal_age_seconds:
                reasons.append(f"Trade signal is stale ({sig_age:.1f}s > {self.policy.max_signal_age_seconds}s).")

        if open_positions_count >= self.policy.max_open_positions:
            reasons.append(f"Maximum open positions reached ({open_positions_count}/{self.policy.max_open_positions}).")

        if current_exposure_lots + order.quantity_lots > self.policy.max_total_exposure_lots:
            reasons.append(
                f"Total exposure {current_exposure_lots + order.quantity_lots:.2f} lots exceeds "
                f"limit {self.policy.max_total_exposure_lots:.2f} lots."
            )

        if account_equity <= 0:
            reasons.append("Account equity is non-positive.")
        else:
            daily_loss_limit = -account_equity * self.policy.max_daily_loss_pct
            if daily_realized_pnl <= daily_loss_limit:
                reasons.append(f"Daily loss limit breached (PnL={daily_realized_pnl:.2f} <= {daily_loss_limit:.2f}).")

        # Stop-loss mandatory for risk sizing
        entry_ref = quote.ask if order.side.value == "BUY" else quote.bid
        computed_risk = 0.0
        computed_risk_pct = 0.0
        if order.stop_loss is None:
            reasons.append("Stop-loss is mandatory for all demo orders.")
        else:
            if order.side.value == "BUY" and order.stop_loss >= entry_ref:
                reasons.append("BUY order stop-loss must be below entry price.")
            elif order.side.value == "SELL" and order.stop_loss <= entry_ref:
                reasons.append("SELL order stop-loss must be above entry price.")
            else:
                spec = FOREX_INSTRUMENTS.get(sym)
                pip = spec.pip_size if spec else 0.0001
                sl_pips = abs(entry_ref - order.stop_loss) / pip
                pip_val = 10.0 if (spec and spec.quote_currency == "USD") else 9.0
                computed_risk = round(sl_pips * pip_val * order.quantity_lots, 2)
                computed_risk_pct = round(computed_risk / max(account_equity, 1.0), 4)
                if computed_risk_pct > self.policy.max_risk_per_trade_pct:
                    reasons.append(
                        f"Per-trade risk {computed_risk_pct * 100:.2f}% exceeds maximum "
                        f"{self.policy.max_risk_per_trade_pct * 100:.2f}%."
                    )

        return RiskDecision(
            approved=len(reasons) == 0,
            reasons=reasons,
            computed_risk_amount=computed_risk,
            computed_risk_pct=computed_risk_pct,
            evaluated_at=ref,
        )
