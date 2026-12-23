"""Unit and API tests for FX fundamental analysis."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.exceptions import InsufficientDataError
from services.research.fundamentals import CurrencyMacroSnapshot, evaluate_fx_fundamentals


def test_fx_fundamentals_carry_and_validation(tmp_path: Path) -> None:
    base = CurrencyMacroSnapshot(currency="EUR", policy_rate_pct=2.5, cpi_yoy_pct=2.2, gdp_yoy_pct=1.4)
    quote = CurrencyMacroSnapshot(currency="USD", policy_rate_pct=4.5, cpi_yoy_pct=2.8, gdp_yoy_pct=2.3)
    rep = evaluate_fx_fundamentals("EURUSD", base, quote)
    assert rep.rate_differential_bps == -200.0
    assert rep.carry_bias == "bearish_base"
    assert -1.0 <= rep.fundamental_score <= 1.0

    bull = evaluate_fx_fundamentals("USDEUR", quote, base)
    assert bull.carry_bias == "bullish_base"

    neut = evaluate_fx_fundamentals("EURUSD", base, base)
    assert neut.carry_bias == "neutral"

    with pytest.raises(InsufficientDataError):
        evaluate_fx_fundamentals("BAD", base, quote)

    cfg = Settings(env="test", database_url=f"sqlite:///{tmp_path / 'fund.db'}", storage_dir=tmp_path / "up")
    client = TestClient(create_app(cfg))
    tok = client.post(
        "/api/v1/auth/register", json={"email": "fund@example.com", "password": "FundPassword#38"}
    ).json()["access_token"]
    res = client.post(
        "/api/v1/research/fundamentals",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "instrument": "EURUSD",
            "base_macro": base.model_dump(),
            "quote_macro": quote.model_dump(),
        },
    )
    assert res.status_code == 200
    assert res.json()["rate_differential_bps"] == -200.0
