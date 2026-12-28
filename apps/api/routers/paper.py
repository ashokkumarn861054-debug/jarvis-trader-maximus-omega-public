"""The paper trading account: orders, positions, journal, and the emergency stop.

Paths keep the ``/demo`` prefix of earlier releases, so existing scripts still work.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.api.deps import Requires, get_container
from core.contracts.schemas import DemoOrderRequest
from core.exceptions import InvalidRequestError
from services.accounts.permissions import DEMO, READ, Principal

router = APIRouter(prefix="/api/v1/demo", tags=["Paper trading"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Trader = Annotated[Principal, Depends(Requires(DEMO))]


class _Body(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)


class ResetRequest(_Body):
    starting_balance: float = Field(ge=100.0, le=10_000_000_000.0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    #: Cancel open positions without settling them. Without this, a reset is refused while any are open.
    void_open: bool = False


class StopRequest(_Body):
    active: bool
    reason: str = Field(default="", max_length=300)


class CloseRequest(_Body):
    quantity: float | None = Field(default=None, gt=0.0)


class PartialCloseRequest(_Body):
    close_lots: float = Field(gt=0.0)


class ProtectionRequest(_Body):
    stop_loss: float | None = Field(default=None, gt=0.0)
    take_profit: float | None = Field(default=None, gt=0.0)


class SplitRequest(_Body):
    ratio: float = Field(gt=0.0, le=1_000.0)


class NoteRequest(_Body):
    note: str = Field(min_length=1, max_length=2_000)
    order_id: str | None = None


@router.get("/account")
def account(request: Request, caller: Reader) -> dict[str, Any]:
    """Your paper account."""
    return get_container(request).paper.ensure_account(caller.user_id)


@router.post("/account/reset")
def reset_account(body: ResetRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Start again with a new balance. Earlier trades stay in the history."""
    return get_container(request).paper.reset_account(
        caller.user_id, body.starting_balance, currency=body.currency, void_open=body.void_open
    )


@router.post("/emergency-stop")
def emergency_stop(body: StopRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Block new positions and cancel waiting orders. Open positions can still be closed."""
    return get_container(request).paper.set_emergency_stop(caller.user_id, body.active, body.reason)


@router.get("/orders")
def list_orders(
    request: Request,
    caller: Reader,
    status: Annotated[str | None, Query(max_length=20)] = None,
    limit: Annotated[int, Query(ge=1, le=1_000)] = 100,
) -> list[dict[str, Any]]:
    """Your paper orders."""
    return get_container(request).paper.reports.orders(caller.user_id, status=status, limit=limit)


@router.post("/orders")
def place_order(body: DemoOrderRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Place a paper order. The independent risk check runs first and cannot be skipped."""
    result = get_container(request).paper.submit_order(caller.user_id, body)
    decision = None
    if result.decision is not None:
        # The signed approval is for the execution engine only.
        decision = result.decision.model_copy(update={"approval_token": None}).model_dump(mode="json")  # nosec B105
    return {**result.order, "risk_decision": decision, "replayed": result.replayed}


@router.post("/orders/preview")
def preview_order(body: DemoOrderRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """The risk decision, estimated price, and charges for an order, without placing it."""
    return get_container(request).paper.preview_order(caller.user_id, body)


@router.post("/orders/evaluate-triggers")
def evaluate_triggers(request: Request, caller: Trader) -> dict[str, Any]:
    """Check waiting orders, stops, and targets now, instead of waiting for the background worker."""
    return get_container(request).paper.process_account(caller.user_id)


@router.post("/orders/{order_id}/close")
def close_position(order_id: str, request: Request, caller: Trader, body: CloseRequest | None = None) -> dict[str, Any]:
    """Close a paper position, all of it unless a quantity is given."""
    quantity = body.quantity if body is not None else None
    return get_container(request).paper.close_position(caller.user_id, order_id, quantity)


@router.post("/orders/{order_id}/partial-close")
def close_part(order_id: str, body: PartialCloseRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Close some lots of a paper position."""
    return get_container(request).paper.close_position(caller.user_id, order_id, body.close_lots)


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: str, request: Request, caller: Trader) -> dict[str, Any]:
    """Cancel a paper order that has not filled."""
    return get_container(request).paper.cancel_order(caller.user_id, order_id)


@router.put("/orders/{order_id}/protection")
def change_protection(order_id: str, body: ProtectionRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Move the stop or the target. A value you leave out stays as it is."""
    if body.stop_loss is None and body.take_profit is None:
        raise InvalidRequestError("Give a new stop, a new target, or both.")
    return get_container(request).paper.change_protection(
        caller.user_id, order_id, stop_loss=body.stop_loss, take_profit=body.take_profit
    )


@router.post("/orders/{order_id}/split")
def apply_split(order_id: str, body: SplitRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Adjust a position for a share split or bonus issue. A 2-for-1 split has the ratio 2."""
    return get_container(request).paper.apply_split(caller.user_id, order_id, body.ratio)


@router.post("/orders/{order_id}/release")
def release_hold(order_id: str, request: Request, caller: Trader) -> dict[str, Any]:
    """Confirm that a large price jump was real, so that the position is checked again."""
    return get_container(request).paper.release_hold(caller.user_id, order_id)


@router.get("/orders/{order_id}/fills")
def fills(order_id: str, request: Request, caller: Reader) -> list[dict[str, Any]]:
    """The fills behind one order."""
    return get_container(request).paper.reports.fills(caller.user_id, order_id)


@router.post("/orders/{order_id}/journal")
def add_order_note(order_id: str, body: NoteRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Add a journal note to an order."""
    return get_container(request).paper.reports.add_note(caller.user_id, body.note, order_id)


@router.get("/journal")
def journal(request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[dict[str, Any]]:
    """Your journal notes."""
    return get_container(request).paper.reports.notes(caller.user_id, limit)


@router.post("/journal")
def add_note(body: NoteRequest, request: Request, caller: Trader) -> dict[str, Any]:
    """Add a journal note."""
    return get_container(request).paper.reports.add_note(caller.user_id, body.note, body.order_id)


@router.get("/portfolio")
def portfolio(request: Request, caller: Reader) -> dict[str, Any]:
    """Equity, positions, and exposure. A value that cannot be known is null, never a guess."""
    return get_container(request).paper.reports.portfolio(caller.user_id)


@router.get("/analytics")
def analytics(request: Request, caller: Reader) -> dict[str, Any]:
    """Results of your closed paper trades."""
    return get_container(request).paper.reports.analytics(caller.user_id)


@router.get("/ledger")
def ledger(
    request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=1_000)] = 200
) -> list[dict[str, Any]]:
    """Every change to the balance. The balance always equals their sum."""
    return get_container(request).paper.reports.ledger(caller.user_id, limit)


@router.get("/reconcile")
def reconcile(request: Request, caller: Reader) -> dict[str, Any]:
    """Check the balance against the ledger and every position against its fills."""
    return get_container(request).paper.reports.reconcile(caller.user_id)
