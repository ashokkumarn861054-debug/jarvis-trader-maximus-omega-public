"""Contract tests for OANDA v20 Practice/Sandbox broker adapter."""

from __future__ import annotations

import httpx
import pytest

from adapters.brokers.oanda_sandbox import OandaPracticeAdapter
from core.exceptions import LiveTradingDisabledError, ProviderUnavailableError


def test_oanda_practice_adapter_contracts_and_live_host_lock() -> None:
    # Live production OANDA host is permanently refused
    with pytest.raises(LiveTradingDisabledError):
        OandaPracticeAdapter(api_token="t", account_id="a", base_url="https://api-fxtrade.oanda.com/v3")  # noqa: S106

    # Unconfigured raises ProviderUnavailableError cleanly
    unconf = OandaPracticeAdapter(api_token=None, account_id=None)
    assert unconf.is_configured() is False
    with pytest.raises(ProviderUnavailableError):
        unconf.get_account_summary()
    with pytest.raises(ProviderUnavailableError):
        unconf.submit_sandbox_market_order("EURUSD", 1000, 1.0800)

    # MockTransport contract test against documented OANDA v20 Practice JSON schemas
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/summary"):
            return httpx.Response(
                200,
                json={
                    "account": {
                        "id": "101-001-1234",
                        "currency": "USD",
                        "balance": "10000.00",
                        "NAV": "10012.50",
                        "openTradeCount": 1,
                    }
                },
            )
        if req.url.path.endswith("/orders"):
            return httpx.Response(
                201,
                json={
                    "orderFillTransaction": {"id": "9981", "instrument": "EUR_USD", "units": "1000", "price": "1.08510"}
                },
            )
        return httpx.Response(404)

    adapter = OandaPracticeAdapter(
        api_token="practice_token",  # noqa: S106
        account_id="101-001-1234",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    summary = adapter.get_account_summary()
    assert summary["mode"] == "SANDBOX_ONLY" and summary["balance"] == 10000.0 and summary["nav"] == 10012.5

    fill = adapter.submit_sandbox_market_order("EURUSD", 1000, stop_loss_price=1.0800, take_profit_price=1.0950)
    assert fill["transaction_id"] == "9981" and fill["instrument"] == "EUR_USD" and fill["price"] == 1.0851

    with pytest.raises(ValueError):
        adapter.submit_sandbox_market_order("EURUSD", 0, stop_loss_price=1.0800)

    # Upstream HTTP 500 error handling
    err_adapter = OandaPracticeAdapter(
        api_token="practice_token",  # noqa: S106
        account_id="101-001-1234",
        client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(500))),
    )
    with pytest.raises(ProviderUnavailableError):
        err_adapter.get_account_summary()
    with pytest.raises(ProviderUnavailableError):
        err_adapter.submit_sandbox_market_order("EURUSD", 1000, 1.0800)
