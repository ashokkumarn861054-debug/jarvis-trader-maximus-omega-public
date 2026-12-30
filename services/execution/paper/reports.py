"""Read-only views of a paper account: orders, positions, results, and the journal."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.contracts.schemas import OrderSide
from core.exceptions import InvalidRequestError, NotFoundError
from core.money import round_money, sum_money
from infrastructure.database.models import (
    AccountLedgerRecord,
    DemoAccountRecord,
    DemoOrderRecord,
    JournalEntryRecord,
    PaperFillRecord,
)
from infrastructure.database.session import DatabaseManager
from services.execution.paper.ledger import CLOSED, OPEN, PENDING, AccountBook, new_id, unrealized
from services.execution.paper.pricing import PriceDesk
from services.risk.authority import AccountState


def _stamp(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def account_dict(account: DemoAccountRecord) -> dict[str, Any]:
    return {
        "account_id": account.id,
        "currency": account.currency,
        "balance": account.balance,
        "starting_balance": account.starting_balance,
        "peak_equity": account.peak_equity,
        "emergency_stop": account.emergency_stop,
        "epoch": account.epoch,
    }


def order_dict(record: DemoOrderRecord) -> dict[str, Any]:
    return {
        "order_id": record.id,
        "instrument": record.instrument,
        "side": record.side,
        "order_type": record.order_type,
        "status": record.status,
        "quantity_lots": record.quantity_lots,
        "initial_quantity": record.initial_quantity,
        "limit_price": record.limit_price,
        "stop_price": record.stop_price,
        "requested_price": record.requested_price,
        "fill_price": record.fill_price,
        "stop_loss": record.stop_loss,
        "take_profit": record.take_profit,
        "spread_cost": record.spread_cost,
        "slippage_cost": record.slippage_cost,
        "commission_cost": record.commission_cost,
        "risk_amount": record.risk_amount,
        "realized_pnl": record.realized_pnl,
        "close_price": record.close_price,
        "close_reason": record.close_reason,
        "rejection_reason": record.rejection_reason,
        "pending_close_quantity": record.pending_close_quantity,
        "hold_reason": None if record.hold_reason == "released" else record.hold_reason,
        "price_source": record.price_source,
        "data_class": record.data_class,
        "strategy_tag": record.strategy_tag,
        "analysis_id": record.analysis_id,
        "expires_at": _stamp(record.expires_at),
        "created_at": _stamp(record.created_at),
        "filled_at": _stamp(record.filled_at),
        "closed_at": _stamp(record.closed_at),
    }


class PaperReports:
    def __init__(self, db: DatabaseManager, book: AccountBook, desk: PriceDesk, clock: Callable[[], datetime]) -> None:
        self._db = db
        self._book = book
        self._desk = desk
        self._clock = clock

    # Orders ---------------------------------------------------------------------------------------------

    def orders(self, user_id: str, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        query = select(DemoOrderRecord).where(DemoOrderRecord.user_id == user_id)
        if status:
            query = query.where(DemoOrderRecord.status == status.upper())
        query = query.order_by(DemoOrderRecord.created_at.desc(), DemoOrderRecord.id.desc())
        with self._db.read_session() as db:
            return [order_dict(r) for r in db.execute(query.limit(max(1, min(limit, 1_000)))).scalars()]

    def fills(self, user_id: str, order_id: str) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(
                select(PaperFillRecord)
                .where(PaperFillRecord.order_id == order_id, PaperFillRecord.user_id == user_id)
                .order_by(PaperFillRecord.created_at.asc())
            ).scalars()
            return [
                {
                    "fill_id": f.id,
                    "kind": f.kind,
                    "side": f.side,
                    "quantity": f.quantity,
                    "reference_price": f.reference_price,
                    "fill_price": f.fill_price,
                    "commission": f.commission,
                    "fx_rate": f.fx_rate,
                    "gross_pnl": f.gross_pnl,
                    "reason": f.reason,
                    "price_source": f.price_source,
                    "data_class": f.data_class,
                    "created_at": f.created_at.isoformat(),
                }
                for f in rows
            ]

    def ledger(self, user_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(
                select(AccountLedgerRecord)
                .where(AccountLedgerRecord.user_id == user_id)
                .order_by(AccountLedgerRecord.id.desc())
                .limit(max(1, min(limit, 1_000)))
            ).scalars()
            return [
                {
                    "kind": r.kind,
                    "amount": r.amount,
                    "balance_after": r.balance_after,
                    "order_id": r.order_id,
                    "epoch": r.epoch,
                    "effective_at": r.effective_at.isoformat(),
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]

    # Portfolio ------------------------------------------------------------------------------------------

    def _snapshot(self, user_id: str) -> tuple[str, list[DemoOrderRecord]]:
        with self._db.session() as db:
            account = self._book.get(db, user_id)
            return account.currency, self._book.active_orders(db, account)

    def account_state(self, user_id: str) -> AccountState:
        """The account as the risk authority would see it now. Used by risk displays and risk agents."""
        currency, active = self._snapshot(user_id)
        marks, _ = self._desk.marks(active, currency)
        with self._db.read_session() as db:
            return self._book.state(db, self._book.get(db, user_id), marks)

    def portfolio(self, user_id: str) -> dict[str, Any]:
        currency, active = self._snapshot(user_id)
        marks, problems = self._desk.marks(active, currency)
        with self._db.read_session() as db:
            account = self._book.get(db, user_id)
            state = self._book.state(db, account, marks)
            active = self._book.active_orders(db, account)
            closed_count, closed_total = db.execute(
                select(func.count(), func.coalesce(func.sum(DemoOrderRecord.realized_pnl), 0.0)).where(
                    DemoOrderRecord.user_id == user_id,
                    DemoOrderRecord.account_epoch == account.epoch,
                    DemoOrderRecord.status == CLOSED,
                )
            ).one()
            discrepancies = self._book.discrepancies(db, account)
            daily_realized = self._book.realized_since(db, account, self._book.day_start(self._clock()))
            base = account_dict(account)
            same_day = account.trading_day == self._book.trading_day(self._clock())
            day_start = account.day_start_equity if same_day else None
        positions: list[dict[str, Any]] = []
        waiting: list[dict[str, Any]] = []
        for order in active:
            row = order_dict(order)
            mark = marks.get(order.instrument)
            problem = problems.get(order.instrument)
            if mark is None:
                row.update(current_price=None, unrealized_pnl=None, market_value=None, price_problem=problem)
            else:
                view = self._book.position_state(order, mark)
                row.update(
                    current_price=mark.exit_price(OrderSide(order.side)),
                    unrealized_pnl=round_money(unrealized(order, mark), currency) if order.status == OPEN else None,
                    market_value=round_money(view.notional, currency),
                    risk_to_stop=round_money(view.risk_to_stop, currency) if view.risk_to_stop is not None else None,
                    sector=view.sector,
                    market=view.market.value,
                    price_is_stale=mark.quote.is_stale,
                    price_state=mark.quote.state.value,
                    price_time=mark.quote.timestamp.isoformat(),
                    price_problem=mark.quote.stale_reason,
                    session_open=mark.quote.session_open,
                )
            (waiting if order.status == PENDING else positions).append(row)
        filled = [p for p in state.positions if p.filled]
        gross = sum(p.notional for p in filled)
        complete = not state.unpriced_symbols
        partial = sum_money((o.realized_pnl for o in active if o.realized_pnl is not None), currency)
        peak = max(state.peak_equity, state.equity)
        measurable = complete and state.equity > 0
        return {
            **base,
            "mode": "PAPER_ONLY",
            "live_trading_enabled": False,
            "equity": round_money(state.equity, currency) if complete else None,
            "equity_is_complete": complete,
            "unpriced_symbols": list(state.unpriced_symbols),
            "stale_symbols": list(state.stale_symbols),
            "unrealized_pnl": round_money(sum(p.unrealized for p in filled), currency) if complete else None,
            "total_realized_pnl": round_money(float(closed_total) + partial, currency),
            "daily_realized_pnl": daily_realized,
            "day_start_equity": day_start,
            "daily_pnl": (
                round_money(state.equity - state.day_start_equity, currency)
                if complete and account.trading_day == self._book.trading_day(self._clock())
                else None
            ),
            "drawdown_pct": round(max(0.0, 1.0 - state.equity / peak) * 100.0, 4) if measurable else None,
            "open_positions_count": len(positions),
            "pending_orders_count": len(waiting),
            "closed_trades_count": int(closed_count),
            "gross_exposure": round_money(gross, currency) if complete else None,
            "gross_exposure_multiple": round(gross / state.equity, 4) if measurable else None,
            "open_risk": round_money(
                sum(p.risk_to_stop if p.risk_to_stop is not None else p.notional for p in filled), currency
            ),
            "data_classes": sorted({str(o.data_class) for o in active if o.data_class}),
            "reconciled": not discrepancies,
            "discrepancies": discrepancies,
            "positions": positions,
            "pending_orders": waiting,
        }

    def _check_books(self, db: Session, user_id: str) -> tuple[list[str], int]:
        account = self._book.get(db, user_id)
        found = self._book.discrepancies(db, account)
        order_problems, checked = self._book.reconcile_orders(db, account)
        return found + order_problems, checked

    def check_books(self, user_id: str) -> dict[str, Any]:
        """The same comparison as :meth:`reconcile`, without writing an audit entry."""
        with self._db.session() as db:
            found, checked = self._check_books(db, user_id)
        return {"reconciled": not found, "discrepancies": found, "orders_checked": checked}

    def all_fills(self, user_id: str, limit: int = 2_000) -> list[dict[str, Any]]:
        """The newest fills of every order, each with its order and instrument."""
        with self._db.read_session() as db:
            rows = db.execute(
                select(PaperFillRecord, DemoOrderRecord.instrument)
                .join(DemoOrderRecord, DemoOrderRecord.id == PaperFillRecord.order_id)
                .where(PaperFillRecord.user_id == user_id)
                .order_by(PaperFillRecord.created_at.desc())
                .limit(max(1, min(limit, 5_000)))
            ).all()
            return [
                {
                    "fill_id": f.id, "order_id": f.order_id, "instrument": instrument, "kind": f.kind, "side": f.side,
                    "quantity": f.quantity, "reference_price": f.reference_price, "fill_price": f.fill_price,
                    "commission": f.commission, "fx_rate": f.fx_rate, "gross_pnl": f.gross_pnl, "reason": f.reason,
                    "price_source": f.price_source, "data_class": f.data_class,
                    "created_at": f.created_at.isoformat(),
                }
                for f, instrument in rows
            ]  # fmt: skip

    def reconcile(self, user_id: str) -> dict[str, Any]:
        """Check the balance against the ledger, and every order against its fills. The result is audited."""
        with self._db.session() as db:
            found, checked = self._check_books(db, user_id)
            self._db.append_audit_event(
                db, "PAPER_ACCOUNT_RECONCILED", user_id, {"orders": checked, "discrepancies": found}
            )
        return {
            "reconciled": not found,
            "discrepancies": found,
            "orders_checked": checked,
            "checked_at": self._clock().isoformat(),
        }

    def analytics(self, user_id: str) -> dict[str, Any]:
        """Results of closed trades since the account was last reset."""
        with self._db.session() as db:
            account = self._book.get(db, user_id)
            closed = list(
                db.execute(
                    select(DemoOrderRecord)
                    .where(
                        DemoOrderRecord.user_id == user_id,
                        DemoOrderRecord.account_epoch == account.epoch,
                        DemoOrderRecord.status == CLOSED,
                    )
                    .order_by(DemoOrderRecord.closed_at.asc(), DemoOrderRecord.id.asc())
                ).scalars()
            )
            starting, currency = account.starting_balance, account.currency
        result = trade_statistics(
            [float(o.realized_pnl or 0.0) for o in closed],
            [o.risk_amount for o in closed],
            starting,
            currency,
            [o.closed_at for o in closed],
        )
        result["total_commission"] = sum_money((o.commission_cost for o in closed), currency)
        result["data_classes"] = sorted({str(o.data_class) for o in closed if o.data_class})
        by_tag: dict[str, list[float]] = {}
        for order in closed:
            by_tag.setdefault(order.strategy_tag or "untagged", []).append(float(order.realized_pnl or 0.0))
        result["by_strategy"] = [
            {"strategy": tag, "trades": len(values), "net_result": sum_money(values, currency)}
            for tag, values in sorted(by_tag.items())
        ]
        return result

    # Journal --------------------------------------------------------------------------------------------

    def add_note(self, user_id: str, note: str, order_id: str | None = None) -> dict[str, Any]:
        text = note.strip()
        if not text or len(text) > 5_000:
            raise InvalidRequestError("A note must have between 1 and 5,000 characters.")
        with self._db.session() as db:
            if order_id is not None:
                owned = db.execute(
                    select(DemoOrderRecord.id).where(DemoOrderRecord.id == order_id, DemoOrderRecord.user_id == user_id)
                ).scalar_one_or_none()
                if owned is None:
                    raise NotFoundError(f"Order '{order_id[:64]}' was not found.")
            entry = JournalEntryRecord(
                id=new_id("note"), user_id=user_id, order_id=order_id, note=text, created_at=self._clock()
            )
            db.add(entry)
            return {"note_id": entry.id, "order_id": order_id, "journal_saved": True, "note": text}

    def notes(self, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(
                select(JournalEntryRecord)
                .where(JournalEntryRecord.user_id == user_id)
                .order_by(JournalEntryRecord.created_at.desc())
                .limit(max(1, min(limit, 500)))
            ).scalars()
            return [
                {"note_id": r.id, "order_id": r.order_id, "note": r.note, "created_at": r.created_at.isoformat()}
                for r in rows
            ]


def trade_statistics(
    results: Sequence[float],
    risks: Sequence[float | None],
    starting_balance: float,
    currency: str,
    closed_at: Sequence[datetime | None] = (),
) -> dict[str, Any]:
    """Win rate, profit factor, expectancy, and drawdown.

    A ratio that cannot be worked out yet is ``None`` with a reason, never a stand-in number.
    """
    wins = [r for r in results if r > 0]
    losses = [r for r in results if r < 0]
    count = len(results)
    gain, loss = sum(wins), -sum(losses)
    equity = peak = starting_balance
    worst = 0.0
    curve: list[dict[str, Any]] = [
        {"step": 0, "equity": round_money(starting_balance, currency), "pnl": 0.0, "closed_at": None}
    ]
    for i, value in enumerate(results):
        equity += value
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak if peak > 0 else 0.0)
        curve.append(
            {
                "step": i + 1,
                "equity": round_money(equity, currency),
                "pnl": round_money(value, currency),
                "closed_at": _stamp(closed_at[i]) if i < len(closed_at) else None,
            }
        )
    multiples = [r / k for r, k in zip(results, risks, strict=False) if k]
    return {
        "currency": currency,
        "total_closed_trades": count,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate": round(len(wins) / count, 4) if count else None,
        "profit_factor": round(gain / loss, 3) if loss > 0 else None,
        "profit_factor_note": None if loss > 0 else "Undefined until at least one trade has lost money.",
        "average_win": round_money(gain / len(wins), currency) if wins else None,
        "average_loss": round_money(-loss / len(losses), currency) if losses else None,
        "expectancy": round_money(sum(results) / count, currency) if count else None,
        "average_r_multiple": round(sum(multiples) / len(multiples), 3) if multiples else None,
        "net_result": round_money(sum(results), currency),
        "max_drawdown_pct": round(worst * 100.0, 4),
        "equity_curve": curve,
        "sample_note": (
            "Fewer than 30 closed trades, so these ratios can change a lot with each new one."
            if 0 < count < 30
            else None
        ),
    }
