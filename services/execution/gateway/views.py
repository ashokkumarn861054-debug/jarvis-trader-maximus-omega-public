"""Orders and accounts at brokers as the interface shows them."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from infrastructure.database.models import (
    BrokerAccountRecord,
    BrokerFillRecord,
    OrderEventRecord,
    OrderIntentRecord,
)
from services.execution.gateway.states import OPEN, OrderState


def text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def when(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def order_digest(order: OrderIntentRecord) -> str:
    """A hash of everything the person is shown before confirming. Confirming sends it back."""
    shown = {
        "order": order.id,
        "account": order.account_id,
        "broker": order.broker,
        "mode": order.mode,
        "instrument": order.instrument,
        "side": order.side,
        "quantity": text(order.quantity),
        "type": order.order_type,
        "limit": text(order.limit_price),
        "trigger": text(order.trigger_price),
        "stop_loss": text(order.stop_loss),
        "take_profit": text(order.take_profit),
        "product": order.product,
        "valid": order.time_in_force,
        "value": text(order.order_value),
        "account_value": text(order.account_value),
    }
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()


def order_view(order: OrderIntentRecord, account: BrokerAccountRecord | None = None) -> dict[str, Any]:
    state = OrderState(order.state)
    view = {
        "id": order.id,
        "account_id": order.account_id,
        "account_label": account.label if account is not None else "",
        "account_hint": account.account_hint if account is not None else "",
        "broker": order.broker,
        "mode": order.mode,
        "origin": order.origin,
        "strategy_tag": order.strategy_tag,
        "instrument": order.instrument,
        "side": order.side,
        "order_type": order.order_type,
        "asked_type": order.preview_json.get("asked_type", order.order_type),
        "product": order.product,
        "time_in_force": order.time_in_force,
        "quantity": text(order.quantity),
        "limit_price": text(order.limit_price),
        "trigger_price": text(order.trigger_price),
        "stop_loss": text(order.stop_loss),
        "take_profit": text(order.take_profit),
        "reduces": order.reduces,
        "state": state.value,
        "state_reason": order.state_reason,
        "is_open": state in OPEN,
        "order_value": text(order.order_value),
        "account_value": text(order.account_value),
        "preview": order.preview_json,
        "limits_version": order.limits_version,
        "our_reference": order.client_ref,
        "broker_order_id": order.broker_order_id,
        "exchange_order_id": order.exchange_order_id,
        "filled_quantity": text(order.filled_quantity),
        "average_price": text(order.average_price),
        "confirm_by": when(order.confirm_by),
        "confirmed_at": when(order.confirmed_at),
        "sent_at": when(order.sent_at),
        "created_at": when(order.created_at),
        "updated_at": when(order.updated_at),
        "ended_at": when(order.ended_at),
    }
    if state is OrderState.DRAFT:
        view["digest"] = order_digest(order)
    return view


def full_view(
    order: OrderIntentRecord,
    account: BrokerAccountRecord | None,
    events: Sequence[OrderEventRecord],
    fills: Sequence[BrokerFillRecord],
) -> dict[str, Any]:
    return {
        **order_view(order, account),
        "checks": order.checks_json,
        "events": [
            {
                "kind": e.kind,
                "source": e.source,
                "from": e.from_state,
                "to": e.to_state,
                "detail": e.detail_json,
                "at": when(e.created_at),
            }
            for e in events
        ],
        "fills": [
            {
                "trade_id": f.trade_id,
                "quantity": text(f.quantity),
                "price": text(f.price),
                "fee": text(f.fee),
                "at": when(f.traded_at or f.created_at),
            }
            for f in fills
        ],
    }
