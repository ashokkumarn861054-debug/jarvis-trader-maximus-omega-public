"""Broker accounts: connecting, signing in, comparing records, and the permission to trade real money.

API keys have no ``broker`` permission, so programs, agents, and AI applications cannot use anything here.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.api.deps import Requires, get_container, request_is_https
from apps.api.proof import Proof, prove
from core.contracts.broker import Environment
from services.accounts.permissions import BROKER, READ, Principal
from services.brokers.catalog import BROKERS
from services.execution.gateway.authorizations import MAX_HOURS, MAX_ORDERS, MAX_SYMBOLS, PHRASE, LiveBounds
from services.execution.gateway.switches import OPEN_ORDER_POLICY

router = APIRouter(prefix="/api/v1/brokers", tags=["Brokers"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Holder = Annotated[Principal, Depends(Requires(BROKER))]

CALLBACK_PATH = "/brokers/callback"


class ConnectRequest(Proof):
    broker: str = Field(max_length=32)
    environment: Environment
    label: str = Field(default="", max_length=80)
    #: The keys the broker's entry in ``GET /brokers`` asks for. Stored encrypted and never shown again.
    credentials: dict[str, str] = Field(max_length=8)


class SignInAnswer(BaseModel):
    state: str = Field(min_length=10, max_length=4_000)
    #: What the broker added to the address: a one-time code, and nothing this application keeps.
    answer: dict[str, str] = Field(max_length=20)


class AcceptRequest(Proof):
    #: Also start the daily loss and drawdown limits again from today's value.
    restart_limits: bool = False


class PermissionRequest(Proof):
    model_config = ConfigDict(allow_inf_nan=False)

    max_order_value: Decimal = Field(gt=0)
    max_day_value: Decimal = Field(gt=0)
    max_orders: int = Field(ge=1, le=MAX_ORDERS)
    max_quantity: Decimal = Field(gt=0)
    symbols: list[str] = Field(min_length=1, max_length=MAX_SYMBOLS)
    sides: list[str] = Field(default=["BUY", "SELL"], min_length=1, max_length=2)
    hours: float = Field(default=4.0, ge=0.25, le=MAX_HOURS)
    phrase: str = Field(max_length=60)


def callback_address(request: Request) -> str:
    """Where a broker sends the person back to. It has to be entered at the broker exactly like this."""
    scheme = "https" if request_is_https(request) else "http"
    return f"{scheme}://{request.headers.get('host', '127.0.0.1:8000')}{CALLBACK_PATH}"


@router.get("")
def list_brokers(request: Request, caller: Reader) -> dict[str, Any]:
    """Every broker that was looked at, what its interface can do, and what this application can do with it."""
    settings = get_container(request).settings
    return {
        "brokers": [info.as_dict() for info in BROKERS.values()],
        "redirect_address": callback_address(request),
        "live_trading_enabled": settings.live_trading_enabled,
        "permission": {
            "phrase": PHRASE,
            "max_order_value": settings.live_max_order_value,
            "max_day_value": settings.live_max_day_value,
            "max_orders": MAX_ORDERS,
            "max_hours": MAX_HOURS,
            "max_symbols": MAX_SYMBOLS,
        },
        "open_order_policy": OPEN_ORDER_POLICY,
    }


@router.get("/accounts")
def list_accounts(request: Request, caller: Holder) -> list[dict[str, Any]]:
    """Your broker accounts, each with its mode, its permission, and what stands in the way of orders."""
    return get_container(request).brokers.overview.accounts(caller.user_id)


@router.post("/accounts")
def connect(body: ConnectRequest, request: Request, caller: Holder) -> dict[str, Any]:
    """Connect an account. Real accounts start read-only, and need your password, and a code if you use one."""
    container = get_container(request)
    if body.environment is Environment.LIVE:
        prove(request, caller, body)
    row = container.brokers.accounts.connect(
        caller.user_id, body.broker, body.environment, body.credentials, body.label
    )
    if row.verified_at is not None:
        container.brokers.sync.sync(row)
    return container.brokers.overview.account(caller.user_id, row.id)


@router.get("/accounts/{account_id}")
def show_account(account_id: str, request: Request, caller: Holder) -> dict[str, Any]:
    """One account with its holdings, its value day by day, and its latest orders."""
    return get_container(request).brokers.overview.account(caller.user_id, account_id)


@router.delete("/accounts/{account_id}")
def disconnect(account_id: str, request: Request, caller: Holder) -> dict[str, Any]:
    """Forget an account's keys. Its order history stays, and nothing changes at the broker."""
    get_container(request).brokers.accounts.disconnect(caller.user_id, account_id)
    return {"status": "disconnected", "account_id": account_id}


@router.post("/accounts/{account_id}/sign-in")
def begin_sign_in(account_id: str, request: Request, caller: Holder) -> dict[str, str]:
    """The address of the broker's own sign-in page. This application never sees that password."""
    accounts = get_container(request).brokers.accounts
    address = callback_address(request)
    return {
        "address": accounts.begin_sign_in(caller.user_id, account_id, address), "redirect_address": address
    }  # fmt: skip


@router.post("/sign-in")
def finish_sign_in(body: SignInAnswer, request: Request, caller: Holder) -> dict[str, Any]:
    """Finish a sign-in with what the broker added to the address of the return page."""
    container = get_container(request)
    row = container.brokers.accounts.finish_sign_in(caller.user_id, body.state, body.answer)
    container.brokers.sync.sync(row)
    return container.brokers.overview.account(caller.user_id, row.id)


@router.post("/accounts/{account_id}/sync")
def compare(account_id: str, request: Request, caller: Holder) -> dict[str, Any]:
    """Compare holdings and orders with the broker's record now."""
    container = get_container(request)
    report = container.brokers.sync.sync(container.brokers.accounts.get(caller.user_id, account_id))
    return {
        "ok": report.ok,
        "detail": report.detail,
        "orders_changed": report.orders_changed,
        "differences": report.differences,
        "account": container.brokers.overview.account(caller.user_id, account_id),
    }


@router.post("/accounts/{account_id}/accept")
def accept_record(account_id: str, body: AcceptRequest, request: Request, caller: Holder) -> dict[str, Any]:
    """Take the broker's record as the right one, after looking at the differences."""
    container = get_container(request)
    prove(request, caller, body)
    report = container.brokers.sync.accept_broker_record(caller.user_id, account_id, restart_limits=body.restart_limits)
    return {
        "ok": report.ok,
        "differences": report.differences,
        "account": container.brokers.overview.account(caller.user_id, account_id),
    }


@router.post("/accounts/{account_id}/permission")
def give_permission(account_id: str, body: PermissionRequest, request: Request, caller: Holder) -> dict[str, Any]:
    """Allow real-money orders in one account, for a few hours, up to amounts and instruments you name."""
    container = get_container(request)
    method = prove(request, caller, body)
    bounds = LiveBounds(
        body.max_order_value, body.max_day_value, body.max_orders, body.max_quantity, tuple(body.symbols),
        tuple(s.upper() for s in body.sides), body.hours,
    )  # fmt: skip
    container.brokers.authorizations.grant(caller.user_id, account_id, bounds, body.phrase, method)
    return container.brokers.overview.account(caller.user_id, account_id)


@router.delete("/accounts/{account_id}/permission")
def end_permission(account_id: str, request: Request, caller: Holder) -> dict[str, Any]:
    """End the permission now. Orders that were already sent stay at the broker until you cancel them."""
    container = get_container(request)
    container.brokers.authorizations.end(caller.user_id, account_id)
    return container.brokers.overview.account(caller.user_id, account_id)
