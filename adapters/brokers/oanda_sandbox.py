"""OANDA v20 adapter for practice accounts.

It can only talk to OANDA's practice host. An order needs the risk authority's signed approval, exactly as a paper
order does. It has been tested against recorded message shapes, not against a real practice account, because that needs
an account and a token that this project does not have.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from core.contracts.schemas import DemoOrderRequest, MarketClass, OrderSide, OrderType, RiskDecision
from core.exceptions import (
    InvalidRequestError,
    LiveTradingDisabledError,
    NotFoundError,
    PermissionDeniedError,
    ProviderUnavailableError,
)
from services.markets.instruments import Instrument
from services.risk.authority import IndependentRiskAuthority

PRACTICE_HOST = "api-fxpractice.oanda.com"
PRACTICE_BASE_URL = f"https://{PRACTICE_HOST}/v3"


@dataclass
class OandaPracticeAdapter:
    api_token: str | None = field(repr=False)
    account_id: str | None = field(repr=False)
    authority: IndependentRiskAuthority | None = None
    base_url: str = PRACTICE_BASE_URL
    timeout_seconds: float = 5.0
    client: httpx.Client | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        parts = urlsplit(self.base_url)
        if parts.scheme != "https" or parts.hostname != PRACTICE_HOST or parts.username or parts.port:
            raise LiveTradingDisabledError()

    def is_configured(self) -> bool:
        return bool(self.api_token and self.account_id)

    # Reading --------------------------------------------------------------------------------------------

    def get_account_summary(self) -> dict[str, Any]:
        account = self._request("GET", "/summary").get("account")
        if not isinstance(account, dict):
            raise ProviderUnavailableError("OANDA's reply had no account in it.")
        return {
            "broker": "oanda_v20_practice",
            "mode": "SANDBOX_ONLY",
            "currency": str(account.get("currency", "")),
            "balance": _number(account.get("balance"), "balance"),
            "nav": _number(account.get("NAV", account.get("balance")), "net asset value"),
            "open_trade_count": int(account.get("openTradeCount", 0)),
        }

    def get_open_trades(self) -> list[dict[str, Any]]:
        trades = self._request("GET", "/openTrades").get("trades", [])
        return [
            {
                "trade_id": str(t.get("id")),
                "instrument": str(t.get("instrument", "")).replace("_", ""),
                "units": _number(t.get("currentUnits"), "units"),
                "price": _number(t.get("price"), "price"),
                "unrealized": _number(t.get("unrealizedPL", 0.0), "unrealized profit"),
                "client_id": (t.get("clientExtensions") or {}).get("id"),
            }
            for t in trades
        ]

    def find_order(self, client_id: str) -> dict[str, Any] | None:
        """Look an order up by our own id. Use it after a timeout, when it is unknown whether the order arrived."""
        try:
            order = self._request("GET", f"/orders/@{_safe_id(client_id)}").get("order", {})
        except NotFoundError:
            return None
        return {"order_id": str(order.get("id")), "state": str(order.get("state")), "client_id": client_id}

    # Ordering -------------------------------------------------------------------------------------------

    def submit_market_order(
        self,
        user_id: str,
        order: DemoOrderRequest,
        decision: RiskDecision,
        instrument: Instrument,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Send one approved market order to the practice account.

        A failed request is never repeated here, because the first one may have been filled.
        """
        if self.authority is None:
            raise PermissionDeniedError("Practice orders need the risk authority, and none is attached.")
        self.authority.verify_approval(decision, user_id, order, now)
        if instrument.market is not MarketClass.FOREX or order.order_type is not OrderType.MARKET:
            raise InvalidRequestError("The practice adapter only sends market orders for currency pairs.")
        if order.stop_loss is None:
            raise InvalidRequestError("A practice order needs a stop-loss.")
        units = order.quantity_lots * instrument.contract_size
        if units < 1 or abs(units - round(units)) > 1e-6:
            raise InvalidRequestError("OANDA trades whole units. Choose a quantity that gives a whole number.")
        signed = round(units) if order.side is OrderSide.BUY else -round(units)
        digits = instrument.precision
        body: dict[str, Any] = {
            "type": "MARKET",
            "instrument": f"{instrument.base_currency}_{instrument.quote_currency}",
            "units": str(signed),
            "timeInForce": "FOK",
            "positionFill": "DEFAULT",
            "stopLossOnFill": {"price": f"{order.stop_loss:.{digits}f}", "timeInForce": "GTC"},
            "clientExtensions": {"id": _safe_id(order.idempotency_key)},
        }
        if order.take_profit is not None:
            body["takeProfitOnFill"] = {"price": f"{order.take_profit:.{digits}f}", "timeInForce": "GTC"}
        reply = self._request("POST", "/orders", {"order": body})
        fill = reply.get("orderFillTransaction")
        if not isinstance(fill, dict):
            reason = str((reply.get("orderCancelTransaction") or {}).get("reason", "no reason given"))
            raise ProviderUnavailableError(f"OANDA did not fill the practice order: {reason}.")
        return {
            "broker": "oanda_v20_practice",
            "mode": "SANDBOX_ONLY",
            "transaction_id": str(fill.get("id")),
            "instrument": instrument.symbol,
            "units": _number(fill.get("units"), "units"),
            "price": _number(fill.get("price"), "price"),
        }

    # Transport ------------------------------------------------------------------------------------------

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """One call. Error text never includes the address, because it contains the account number."""
        if not self.is_configured():
            raise ProviderUnavailableError("The OANDA practice account is not configured.")
        send: Callable[..., httpx.Response] = self.client.request if self.client is not None else httpx.request
        try:
            reply = send(
                method,
                f"{self.base_url}/accounts/{self.account_id}{path}",
                headers={"Authorization": f"Bearer {self.api_token}", "Accept-Datetime-Format": "RFC3339"},
                json=body,
                timeout=self.timeout_seconds,
            )
        except httpx.TimeoutException:
            detail = " Check whether the order arrived before sending it again." if method == "POST" else ""
            raise ProviderUnavailableError(f"OANDA did not answer in time.{detail}") from None
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(f"OANDA could not be reached ({type(exc).__name__}).") from None
        if reply.status_code in (401, 403):
            raise ProviderUnavailableError("OANDA refused the practice token or account.")
        if reply.status_code == 404:
            raise NotFoundError("OANDA has no record of that.")
        try:
            data = reply.json()
        except ValueError:
            data = None
        if reply.status_code >= 400:
            code = data.get("errorCode") if isinstance(data, dict) else None
            raise ProviderUnavailableError(f"OANDA answered with an error ({code or reply.status_code}).")
        if not isinstance(data, dict):
            raise ProviderUnavailableError("OANDA's reply could not be read.")
        return data


def _number(value: Any, name: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ProviderUnavailableError(f"OANDA's reply had no usable {name}.") from None


def _safe_id(raw: str) -> str:
    """OANDA limits client ids to 128 characters. Anything unusual is replaced so it cannot change the address."""
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in raw)[:128]
