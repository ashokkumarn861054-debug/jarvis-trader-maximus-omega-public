"""Orders for broker accounts, in two steps, and the emergency stops.

Preparing an order sends nothing: it runs every check and shows what would happen. Confirming sends back the digest of
exactly what was shown, and every check runs again before the order leaves.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.api.deps import Requires, get_container
from apps.api.proof import Proof, prove
from core.contracts.broker import BrokerOrderRequest, OrderOrigin
from services.accounts.permissions import ADMIN, BROKER, READ, Principal
from services.execution.gateway.overview import stop_view

router = APIRouter(prefix="/api/v1", tags=["Broker orders"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Holder = Annotated[Principal, Depends(Requires(BROKER))]


class PrepareRequest(BrokerOrderRequest):
    #: Where the draft came from: "person", "voice", or "assistant". Every kind needs the same confirmation.
    origin: OrderOrigin = OrderOrigin.PERSON


class Confirmation(BaseModel):
    digest: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]+$")


class ChangeRequest(BaseModel):
    """Without ``digest`` the change is only checked and shown. With it, the change that was shown is sent."""

    model_config = ConfigDict(allow_inf_nan=False)

    limit_price: float | None = Field(default=None, gt=0)
    trigger_price: float | None = Field(default=None, gt=0)
    quantity: float | None = Field(default=None, gt=0)
    digest: str | None = Field(default=None, max_length=64)


class ResolveRequest(BaseModel):
    """What the owner saw on the broker's own page, for a sandbox that cannot be asked."""

    found: bool
    broker_order_id: str = Field(default="", max_length=64)


class StopRequest(BaseModel):
    scope: str = Field(max_length=16)
    #: The account's id or the strategy's name. Empty for "all" and "server".
    target: str = Field(default="", max_length=64)
    reason: str = Field(default="", max_length=300)


@router.get("/broker-orders")
def list_orders(
    request: Request,
    caller: Holder,
    account_id: Annotated[str | None, Query(max_length=64)] = None,
    open_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    """Your orders at brokers, newest first, drafts and refused ones included."""
    return get_container(request).brokers.gateway.listed(
        caller.user_id, account_id=account_id, only_open=open_only, limit=limit
    )


@router.post("/broker-orders")
def prepare(body: PrepareRequest, request: Request, caller: Holder) -> dict[str, Any]:
    """Check an order and show exactly what would be sent. Nothing leaves this computer."""
    order = BrokerOrderRequest(**body.model_dump(exclude={"origin"}))
    return get_container(request).brokers.gateway.prepare(caller.user_id, order, body.origin)


@router.get("/broker-orders/{order_id}")
def show_order(order_id: str, request: Request, caller: Holder) -> dict[str, Any]:
    """One order with every check, every step it took, and its fills."""
    return get_container(request).brokers.gateway.detail(caller.user_id, order_id)


@router.post("/broker-orders/{order_id}/confirm")
def confirm(order_id: str, body: Confirmation, request: Request, caller: Holder) -> dict[str, Any]:
    """Send the order that was shown. Every check runs again first, and it is never sent twice."""
    return get_container(request).brokers.gateway.confirm(caller.user_id, order_id, body.digest)


@router.post("/broker-orders/{order_id}/cancel")
def cancel(order_id: str, request: Request, caller: Holder) -> dict[str, Any]:
    """Withdraw a draft, or ask the broker to cancel an order that is waiting there."""
    return get_container(request).brokers.gateway.cancel(caller.user_id, order_id)


@router.post("/broker-orders/{order_id}/change")
def change(order_id: str, body: ChangeRequest, request: Request, caller: Holder) -> dict[str, Any]:
    """Change the price or the quantity of an order that is waiting, in the same two steps."""
    return get_container(request).brokers.gateway.change(
        caller.user_id, order_id, limit=body.limit_price, trigger=body.trigger_price, quantity=body.quantity,
        shown=body.digest,
    )  # fmt: skip


@router.post("/broker-orders/{order_id}/resolve")
def resolve(order_id: str, body: ResolveRequest, request: Request, caller: Holder) -> dict[str, Any]:
    """Say what you saw at the broker, when a sandbox cannot answer whether it has the order."""
    return get_container(request).brokers.gateway.resolve(
        caller.user_id, order_id, found=body.found, broker_order_id=body.broker_order_id
    )


# Emergency stops ----------------------------------------------------------------------------------------


@router.get("/emergency-stops")
def list_stops(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """Every emergency stop that is on for you."""
    return [stop_view(stop) for stop in get_container(request).switches.listed(caller.user_id)]


@router.post("/emergency-stops")
def turn_on(body: StopRequest, request: Request, caller: Holder) -> dict[str, Any]:
    """Block new orders at once, then cancel the ones that would add risk. Positions stay as they are."""
    container = get_container(request)
    stop = container.brokers.gateway.stop(
        caller.user_id, body.scope, body.target, body.reason, is_admin=ADMIN in caller.scopes
    )
    paper = None
    if stop.scope == "all":
        paper = container.paper.set_emergency_stop(caller.user_id, True, body.reason)
    reports = [
        container.brokers.gateway.enforce_stops(account)
        for account in container.brokers.gateway.accounts_stopped_by(stop, caller.user_id)
    ]
    return {"stop": stop_view(stop), "accounts": reports, "paper": paper}


@router.post("/emergency-stops/{stop_id}/clear")
def turn_off(stop_id: str, body: Proof, request: Request, caller: Holder) -> dict[str, Any]:
    """Turn a stop off. This needs your password, and a code if you use one."""
    container = get_container(request)
    prove(request, caller, body)
    stop = container.switches.clear(caller.user_id, stop_id, is_admin=ADMIN in caller.scopes)
    if stop.scope == "all":
        container.paper.set_emergency_stop(caller.user_id, False, "The emergency stop for all accounts was turned off.")
    return {"status": "cleared", "id": stop.id, "scope": stop.scope}
