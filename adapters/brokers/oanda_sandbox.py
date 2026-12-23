"""OANDA v20 Practice/Sandbox Broker Adapter (fail-closed: live trade host permanently blocked)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from core.exceptions import LiveTradingDisabledError, ProviderUnavailableError

PRACTICE_BASE_URL = "https://api-fxpractice.oanda.com/v3"


@dataclass
class OandaPracticeAdapter:
    """Genuine OANDA v20 REST adapter restricted strictly to the Practice/Sandbox environment.

    Never connects to api-fxtrade.oanda.com while live_trading_enabled=False.
    """

    api_token: str | None
    account_id: str | None
    base_url: str = PRACTICE_BASE_URL
    timeout_seconds: float = 5.0
    client: httpx.Client | None = None

    def __post_init__(self) -> None:
        if "fxtrade.oanda.com" in self.base_url.lower() or not self.base_url.startswith(PRACTICE_BASE_URL):
            raise LiveTradingDisabledError()

    def is_configured(self) -> bool:
        return bool(self.api_token and self.account_id)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }

    def get_account_summary(self) -> dict[str, Any]:
        if not self.is_configured():
            raise ProviderUnavailableError("OANDA Practice credentials (token & account_id) are not configured.")
        url = f"{self.base_url}/accounts/{self.account_id}/summary"
        try:
            getter = self.client.get if self.client is not None else httpx.get
            resp = getter(url, headers=self._headers(), timeout=self.timeout_seconds)
            resp.raise_for_status()
            acct = resp.json().get("account", {})
            return {
                "broker": "oanda_v20_practice",
                "mode": "SANDBOX_ONLY",
                "account_id": acct.get("id", self.account_id),
                "currency": acct.get("currency", "USD"),
                "balance": float(acct.get("balance", 0.0)),
                "nav": float(acct.get("NAV", acct.get("balance", 0.0))),
                "open_trade_count": int(acct.get("openTradeCount", 0)),
            }
        except Exception as exc:
            raise ProviderUnavailableError(f"OANDA Practice summary request failed: {exc}") from exc

    def submit_sandbox_market_order(
        self,
        instrument: str,
        units: int,
        stop_loss_price: float,
        take_profit_price: float | None = None,
    ) -> dict[str, Any]:
        if not self.is_configured():
            raise ProviderUnavailableError("OANDA Practice credentials are not configured.")
        if units == 0:
            raise ValueError("Order units must be non-zero.")
        sym = f"{instrument[:3]}_{instrument[3:]}" if len(instrument) == 6 and "_" not in instrument else instrument
        order_body: dict[str, Any] = {
            "order": {
                "type": "MARKET",
                "instrument": sym.upper(),
                "units": str(units),
                "timeInForce": "FOK",
                "stopLossOnFill": {"price": f"{stop_loss_price:.5f}"},
            }
        }
        if take_profit_price is not None:
            order_body["order"]["takeProfitOnFill"] = {"price": f"{take_profit_price:.5f}"}

        url = f"{self.base_url}/accounts/{self.account_id}/orders"
        try:
            poster = self.client.post if self.client is not None else httpx.post
            resp = poster(url, headers=self._headers(), json=order_body, timeout=self.timeout_seconds)
            resp.raise_for_status()
            data = resp.json()
            fill = data.get("orderFillTransaction", {})
            return {
                "broker": "oanda_v20_practice",
                "mode": "SANDBOX_ONLY",
                "transaction_id": fill.get("id"),
                "instrument": fill.get("instrument", sym.upper()),
                "units": fill.get("units", str(units)),
                "price": float(fill.get("price", 0.0)) if fill.get("price") else None,
            }
        except Exception as exc:
            raise ProviderUnavailableError(f"OANDA Practice order failed: {exc}") from exc
