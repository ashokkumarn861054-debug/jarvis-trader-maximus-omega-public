"""Demo-only paper execution engine v3.2: configurable balance, partial closes, analytics, equity curve & journal."""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.forex.registry import FOREX_INSTRUMENTS
from core.contracts.schemas import DemoOrderRequest, OrderSide, OrderStatus, RiskDecision
from core.exceptions import RiskRejectionError
from infrastructure.database.models import DemoAccountRecord, DemoOrderRecord
from infrastructure.database.session import DatabaseManager
from services.market_data.service import MarketDataService
from services.risk.authority import IndependentRiskAuthority


class DemoExecutionEngine:
    """Executes paper trades strictly through the IndependentRiskAuthority."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        market_data: MarketDataService,
        risk_authority: IndependentRiskAuthority,
        slippage_pips: float = 0.3,
        commission_per_lot: float = 3.5,
    ) -> None:
        self.db_manager = db_manager
        self.market_data = market_data
        self.risk_authority = risk_authority
        self.slippage_pips = slippage_pips
        self.commission_per_lot = commission_per_lot

    def get_or_create_account(self, db: Session, user_id: str) -> DemoAccountRecord:
        acct = db.execute(select(DemoAccountRecord).where(DemoAccountRecord.user_id == user_id)).scalar_one_or_none()
        if acct is None:
            acct = DemoAccountRecord(
                id=f"demo_{uuid.uuid4().hex[:12]}",
                user_id=user_id,
                currency="USD",
                balance=10000.0,
                equity=10000.0,
                daily_realized_pnl=0.0,
                emergency_stop=False,
            )
            db.add(acct)
            db.flush()
        return acct

    def reset_account_balance(self, db: Session, user_id: str, starting_balance: float) -> DemoAccountRecord:
        if starting_balance < 100.0 or starting_balance > 10_000_000.0:
            raise RiskRejectionError("Starting demo balance must be between $100 and $10,000,000.")
        acct = self.get_or_create_account(db, user_id)
        acct.balance = round(starting_balance, 2)
        acct.equity = round(starting_balance, 2)
        acct.daily_realized_pnl = 0.0
        acct.updated_at = datetime.now(UTC)
        self.db_manager.append_audit_event(
            db, "DEMO_ACCOUNT_RESET", user_id, {"account_id": acct.id, "starting_balance": acct.balance}
        )
        return acct

    def set_emergency_stop(self, db: Session, user_id: str, active: bool) -> DemoAccountRecord:
        acct = self.get_or_create_account(db, user_id)
        acct.emergency_stop = active
        acct.updated_at = datetime.now(UTC)
        self.db_manager.append_audit_event(
            db, "EMERGENCY_STOP_UPDATED", user_id, {"account_id": acct.id, "emergency_stop": active}
        )
        return acct

    def submit_order(
        self, db: Session, user_id: str, request: DemoOrderRequest
    ) -> tuple[DemoOrderRecord, RiskDecision]:
        acct = self.get_or_create_account(db, user_id)
        quote = self.market_data.get_quote(request.instrument, require_fresh=False)

        existing_dup = db.execute(
            select(DemoOrderRecord).where(DemoOrderRecord.idempotency_key == request.idempotency_key)
        ).scalar_one_or_none()

        open_orders = (
            db.execute(
                select(DemoOrderRecord).where(
                    DemoOrderRecord.user_id == user_id,
                    DemoOrderRecord.status == OrderStatus.FILLED.value,
                )
            )
            .scalars()
            .all()
        )
        current_exposure = sum(o.quantity_lots for o in open_orders)

        decision = self.risk_authority.evaluate_order(
            request,
            quote,
            account_equity=acct.equity,
            daily_realized_pnl=acct.daily_realized_pnl,
            open_positions_count=len(open_orders),
            open_instruments=[o.instrument for o in open_orders],
            current_exposure_lots=current_exposure,
            emergency_stop_active=acct.emergency_stop,
            is_duplicate_key=existing_dup is not None,
        )

        spec = FOREX_INSTRUMENTS.get(request.instrument.upper())
        pip = spec.pip_size if spec else 0.0001
        req_price = quote.ask if request.side == OrderSide.BUY else quote.bid

        if not decision.approved:
            if existing_dup is None:
                rej = DemoOrderRecord(
                    id=f"ord_{uuid.uuid4().hex[:14]}",
                    user_id=user_id,
                    account_id=acct.id,
                    idempotency_key=request.idempotency_key,
                    instrument=request.instrument.upper(),
                    side=request.side.value,
                    quantity_lots=request.quantity_lots,
                    requested_price=req_price,
                    fill_price=None,
                    stop_loss=request.stop_loss,
                    take_profit=request.take_profit,
                    status=OrderStatus.REJECTED.value,
                    rejection_reason="; ".join(decision.reasons),
                )
                db.add(rej)
                db.flush()
            self.db_manager.append_audit_event(
                db,
                "DEMO_ORDER_REJECTED",
                user_id,
                {"instrument": request.instrument.upper(), "reasons": decision.reasons},
            )
            raise RiskRejectionError("; ".join(decision.reasons), reasons=decision.reasons)

        slippage_delta = self.slippage_pips * pip
        fill_price = req_price + slippage_delta if request.side == OrderSide.BUY else req_price - slippage_delta
        precision = spec.precision if spec else 5
        fill_price = round(fill_price, precision)

        spread_cost = round((quote.spread / pip) * 10.0 * request.quantity_lots, 2)
        slippage_cost = round(self.slippage_pips * 10.0 * request.quantity_lots, 2)
        commission_cost = round(self.commission_per_lot * request.quantity_lots, 2)

        order = DemoOrderRecord(
            id=f"ord_{uuid.uuid4().hex[:14]}",
            user_id=user_id,
            account_id=acct.id,
            idempotency_key=request.idempotency_key,
            instrument=request.instrument.upper(),
            side=request.side.value,
            quantity_lots=request.quantity_lots,
            requested_price=req_price,
            fill_price=fill_price,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            commission_cost=commission_cost,
            stop_loss=request.stop_loss,
            take_profit=request.take_profit,
            status=OrderStatus.FILLED.value,
        )
        db.add(order)
        acct.balance = round(acct.balance - commission_cost, 2)
        acct.equity = acct.balance
        acct.updated_at = datetime.now(UTC)
        db.flush()

        self.db_manager.append_audit_event(
            db,
            "DEMO_ORDER_FILLED",
            user_id,
            {
                "order_id": order.id,
                "instrument": order.instrument,
                "side": order.side,
                "lots": order.quantity_lots,
                "fill_price": fill_price,
                "commission": commission_cost,
            },
        )
        return order, decision

    def partial_close_position(self, db: Session, user_id: str, order_id: str, close_lots: float) -> dict[str, Any]:
        """Partially close an open paper position and book realized P&L for the closed slice."""
        order = db.execute(
            select(DemoOrderRecord).where(
                DemoOrderRecord.id == order_id,
                DemoOrderRecord.user_id == user_id,
                DemoOrderRecord.status == OrderStatus.FILLED.value,
            )
        ).scalar_one_or_none()
        if order is None:
            raise RiskRejectionError(f"Open demo position '{order_id}' not found.")
        if close_lots <= 0.0 or close_lots >= order.quantity_lots:
            raise RiskRejectionError("close_lots must be strictly between 0 and current open lots.")

        quote = self.market_data.get_quote(order.instrument, require_fresh=True)
        spec = FOREX_INSTRUMENTS[order.instrument]
        close_price = quote.bid if order.side == OrderSide.BUY.value else quote.ask
        fill_p = order.fill_price or order.requested_price
        pips = (close_price - fill_p) / spec.pip_size
        if order.side == OrderSide.SELL.value:
            pips = -pips
        pip_val = 10.0 if spec.quote_currency == "USD" else 9.0
        slice_comm = round(self.commission_per_lot * close_lots, 2)
        net_pnl = round(pips * pip_val * close_lots - slice_comm, 2)

        order.quantity_lots = round(order.quantity_lots - close_lots, 2)
        order.realized_pnl = round((order.realized_pnl or 0.0) + net_pnl, 2)

        acct = self.get_or_create_account(db, user_id)
        acct.balance = round(acct.balance + net_pnl, 2)
        acct.equity = acct.balance
        acct.daily_realized_pnl = round(acct.daily_realized_pnl + net_pnl, 2)
        acct.updated_at = datetime.now(UTC)

        self.db_manager.append_audit_event(
            db,
            "DEMO_POSITION_PARTIAL_CLOSED",
            user_id,
            {"order_id": order.id, "closed_lots": close_lots, "remaining_lots": order.quantity_lots, "pnl": net_pnl},
        )
        return {
            "order_id": order.id,
            "closed_lots": close_lots,
            "remaining_lots": order.quantity_lots,
            "slice_realized_pnl": net_pnl,
            "balance": acct.balance,
        }

    def close_position(self, db: Session, user_id: str, order_id: str) -> DemoOrderRecord:
        order = db.execute(
            select(DemoOrderRecord).where(
                DemoOrderRecord.id == order_id,
                DemoOrderRecord.user_id == user_id,
                DemoOrderRecord.status == OrderStatus.FILLED.value,
            )
        ).scalar_one_or_none()
        if order is None:
            raise RiskRejectionError(f"Open demo position '{order_id}' not found.")

        quote = self.market_data.get_quote(order.instrument, require_fresh=True)
        spec = FOREX_INSTRUMENTS[order.instrument]
        close_price = quote.bid if order.side == OrderSide.BUY.value else quote.ask
        fill_p = order.fill_price or order.requested_price
        pips = (close_price - fill_p) / spec.pip_size
        if order.side == OrderSide.SELL.value:
            pips = -pips
        pip_val = 10.0 if spec.quote_currency == "USD" else 9.0
        gross_pnl = pips * pip_val * order.quantity_lots
        net_pnl = round(gross_pnl - order.commission_cost, 2)

        order.status = OrderStatus.CLOSED.value
        order.realized_pnl = round((order.realized_pnl or 0.0) + net_pnl, 2)
        order.closed_at = datetime.now(UTC)

        acct = self.get_or_create_account(db, user_id)
        acct.balance = round(acct.balance + net_pnl, 2)
        acct.equity = acct.balance
        acct.daily_realized_pnl = round(acct.daily_realized_pnl + net_pnl, 2)
        acct.updated_at = datetime.now(UTC)

        self.db_manager.append_audit_event(
            db,
            "DEMO_POSITION_CLOSED",
            user_id,
            {"order_id": order.id, "close_price": close_price, "realized_pnl": order.realized_pnl},
        )
        return order

    def portfolio_summary(self, db: Session, user_id: str) -> dict[str, Any]:
        acct = self.get_or_create_account(db, user_id)
        orders = (
            db.execute(
                select(DemoOrderRecord)
                .where(DemoOrderRecord.user_id == user_id)
                .order_by(DemoOrderRecord.created_at.asc())
            )
            .scalars()
            .all()
        )
        open_positions = [o for o in orders if o.status == OrderStatus.FILLED.value]
        closed_trades = [o for o in orders if o.status == OrderStatus.CLOSED.value]
        total_realized = round(sum(o.realized_pnl or 0.0 for o in closed_trades), 2)

        unrealized = 0.0
        for pos in open_positions:
            with contextlib.suppress(Exception):
                q = self.market_data.get_quote(pos.instrument, require_fresh=False)
                spec = FOREX_INSTRUMENTS[pos.instrument]
                mark = q.bid if pos.side == OrderSide.BUY.value else q.ask
                pips = (mark - (pos.fill_price or pos.requested_price)) / spec.pip_size
                if pos.side == OrderSide.SELL.value:
                    pips = -pips
                pip_val = 10.0 if spec.quote_currency == "USD" else 9.0
                unrealized += pips * pip_val * pos.quantity_lots
        unrealized = round(unrealized, 2)

        return {
            "account_id": acct.id,
            "mode": "DEMO_ONLY",
            "live_trading_enabled": False,
            "currency": acct.currency,
            "balance": acct.balance,
            "unrealized_pnl": unrealized,
            "equity": round(acct.balance + unrealized, 2),
            "daily_realized_pnl": acct.daily_realized_pnl,
            "total_realized_pnl": total_realized,
            "emergency_stop": acct.emergency_stop,
            "open_positions_count": len(open_positions),
            "closed_trades_count": len(closed_trades),
            "total_exposure_lots": round(sum(o.quantity_lots for o in open_positions), 2),
        }

    def performance_analytics(self, db: Session, user_id: str) -> dict[str, Any]:
        """Compute win rate, profit factor, max drawdown, and equity curve over closed paper trades."""
        acct = self.get_or_create_account(db, user_id)
        closed = (
            db.execute(
                select(DemoOrderRecord)
                .where(
                    DemoOrderRecord.user_id == user_id,
                    DemoOrderRecord.status == OrderStatus.CLOSED.value,
                )
                .order_by(DemoOrderRecord.closed_at.asc())
            )
            .scalars()
            .all()
        )
        pnls = [float(o.realized_pnl or 0.0) for o in closed]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        total = len(pnls)
        win_rate = round(len(wins) / total, 4) if total else 0.0
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        profit_factor = round(gross_win / gross_loss, 3) if gross_loss > 0 else round(gross_win, 3)

        # Reconstruct equity curve
        start_eq = max(100.0, round(acct.balance - sum(pnls), 2))
        eq = start_eq
        peak = start_eq
        max_dd = 0.0
        curve: list[dict[str, Any]] = [{"step": 0, "equity": start_eq}]
        for idx, p in enumerate(pnls, start=1):
            eq = round(eq + p, 2)
            peak = max(peak, eq)
            max_dd = max(max_dd, (peak - eq) / max(peak, 1e-9))
            curve.append({"step": idx, "equity": eq, "pnl": p})

        return {
            "total_closed_trades": total,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": win_rate,
            "profit_factor": profit_factor,
            "max_drawdown_pct": round(max_dd * 100.0, 2),
            "equity_curve": curve,
        }

    def add_journal_note(self, db: Session, user_id: str, order_id: str, note: str) -> dict[str, Any]:
        order = db.execute(
            select(DemoOrderRecord).where(
                DemoOrderRecord.id == order_id,
                DemoOrderRecord.user_id == user_id,
            )
        ).scalar_one_or_none()
        if order is None:
            raise RiskRejectionError(f"Demo order '{order_id}' not found.")
        self.db_manager.append_audit_event(
            db, "TRADE_JOURNAL_ENTRY", user_id, {"order_id": order.id, "note": note[:1000]}
        )
        return {"order_id": order.id, "journal_saved": True, "note": note[:1000]}

    def evaluate_sl_tp_triggers(self, db: Session, user_id: str) -> dict[str, Any]:
        """Automatically close open paper positions whose live quote crossed SL or TP."""
        open_orders = (
            db.execute(
                select(DemoOrderRecord).where(
                    DemoOrderRecord.user_id == user_id,
                    DemoOrderRecord.status == OrderStatus.FILLED.value,
                )
            )
            .scalars()
            .all()
        )
        closed_ids: list[str] = []
        for order in open_orders:
            q = self.market_data.get_quote(order.instrument, require_fresh=False)
            if q.is_stale:
                continue
            mark = q.bid if order.side == OrderSide.BUY.value else q.ask
            hit = False
            if order.side == OrderSide.BUY.value:
                if (order.stop_loss is not None and mark <= order.stop_loss) or (
                    order.take_profit is not None and mark >= order.take_profit
                ):
                    hit = True
            else:
                if (order.stop_loss is not None and mark >= order.stop_loss) or (
                    order.take_profit is not None and mark <= order.take_profit
                ):
                    hit = True
            if hit:
                self.close_position(db, user_id, order.id)
                closed_ids.append(order.id)
        return {"closed_count": len(closed_ids), "closed_order_ids": closed_ids}
