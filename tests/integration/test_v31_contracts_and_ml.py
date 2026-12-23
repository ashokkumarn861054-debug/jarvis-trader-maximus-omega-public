"""Contract tests (httpx.MockTransport), visual chart annotator, and walk-forward ML regime tests."""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.exceptions import ProviderUnavailableError
from services.ai_gateway.gateway import AIGateway, HTTPExternalAIAdapter
from services.market_data.adapters import AlphaVantageAdapter, TwelveDataAdapter


def _mock_client(handler: object) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]


def test_external_ai_adapters_contract_and_circuit_breaker() -> None:
    def openai_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"summary": "Bullish EMA alignment", "alternative_scenario": "Break below support"}
                            )
                        }
                    }
                ],
                "usage": {"total_tokens": 200},
            },
        )

    def anthropic_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"content": [{"text": "Anthropic concise analysis"}], "usage": {"output_tokens": 150}}
        )

    def gemini_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "Gemini grounded analysis"}]}}],
                "usageMetadata": {"totalTokenCount": 180},
            },
        )

    def ollama_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"response": "Local llama3.2 response", "eval_count": 90})

    def rate_limit_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate_limit"})

    gw = AIGateway(Settings(env="test", ai_primary_provider="openai"))
    gw.register_adapter(
        "openai",
        HTTPExternalAIAdapter(
            name="openai",
            model="gpt-4o-mini",
            endpoint="https://mock/oai",
            api_key="k",
            client=_mock_client(openai_handler),
        ),
    )
    gw.register_adapter(
        "anthropic",
        HTTPExternalAIAdapter(
            name="anthropic",
            model="claude",
            endpoint="https://mock/ant",
            api_key="k",
            client=_mock_client(anthropic_handler),
        ),
    )
    gw.register_adapter(
        "gemini",
        HTTPExternalAIAdapter(
            name="gemini", model="gemini", endpoint="https://mock/gem", api_key="k", client=_mock_client(gemini_handler)
        ),
    )
    gw.register_adapter(
        "ollama",
        HTTPExternalAIAdapter(
            name="ollama",
            model="llama3.2:3b",
            endpoint="http://mock/oll",
            api_key=None,
            client=_mock_client(ollama_handler),
        ),
    )

    r_oai = gw.synthesize({"instrument": "EURUSD"}, preferred_provider="openai")
    assert r_oai.provider == "openai" and "Bullish" in r_oai.summary and r_oai.estimated_tokens == 200

    r_ant = gw.synthesize({"instrument": "EURUSD"}, preferred_provider="anthropic")
    assert r_ant.provider == "anthropic" and "Anthropic" in r_ant.summary

    r_gem = gw.synthesize({"instrument": "EURUSD"}, preferred_provider="gemini")
    assert r_gem.provider == "gemini" and "Gemini" in r_gem.summary

    r_oll = gw.synthesize({"instrument": "EURUSD"}, preferred_provider="ollama")
    assert r_oll.provider == "ollama" and "llama3.2" in r_oll.summary

    # Rate-limit triggers graceful fallback & opens circuit breaker after 3 failures
    gw.register_adapter(
        "openai",
        HTTPExternalAIAdapter(
            name="openai",
            model="gpt-4o-mini",
            endpoint="https://mock/oai",
            api_key="k",
            client=_mock_client(rate_limit_handler),
        ),
    )
    for _ in range(3):
        fb = gw.synthesize({"instrument": "EURUSD"}, preferred_provider="openai")
        assert fb.provider == "deterministic_local" and fb.degraded_mode is True
    statuses = {s["provider"]: s for s in gw.provider_status()}
    assert statuses["openai"]["circuit_open"] is True


def test_market_data_adapters_contract_and_circuit_breaker() -> None:
    td_ok = TwelveDataAdapter(
        api_key="test_key",
        client=_mock_client(lambda _r: httpx.Response(200, json={"price": "1.08750"})),
    )
    q1 = td_ok.fetch_quote("EURUSD")
    assert q1.is_verified_external is True and q1.bid == 1.0875

    av_ok = AlphaVantageAdapter(
        api_key="test_key",
        client=_mock_client(
            lambda _r: httpx.Response(
                200, json={"Realtime Currency Exchange Rate": {"8. Bid Price": "1.2681", "9. Ask Price": "1.2683"}}
            )
        ),
    )
    q2 = av_ok.fetch_quote("GBPUSD")
    assert q2.is_verified_external is True and q2.bid == 1.2681 and q2.ask == 1.2683

    td_fail = TwelveDataAdapter(
        api_key="test_key",
        client=_mock_client(lambda _r: httpx.Response(500, json={"message": "down"})),
    )
    for _ in range(3):
        with pytest.raises(ProviderUnavailableError):
            td_fail.fetch_quote("EURUSD")
    assert td_fail.breaker.is_open() is True
    with pytest.raises(ProviderUnavailableError):
        td_fail.fetch_quote("EURUSD")


def test_screenshot_annotator_and_ml_regime_endpoints(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'v31.db'}",
        storage_dir=tmp_path / "uploads",
        rate_limit_per_minute=500,
    )
    client = TestClient(create_app(cfg))
    tok = client.post(
        "/api/v1/auth/register", json={"email": "v31@example.com", "password": "StrongPassword#31"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # Visual annotation PNG endpoint
    img = Image.new("RGB", (800, 480), (245, 248, 252))
    draw = ImageDraw.Draw(img)
    draw.text((20, 15), "EURUSD H1", fill=(10, 15, 30))
    for i in range(10):
        draw.rectangle([(60 + i * 50, 200), (72 + i * 50, 240)], fill=(22, 163, 74))
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    ann = client.post(
        "/api/v1/screenshots/annotate",
        headers=headers,
        files={"file": ("chart.png", buf.getvalue(), "image/png")},
    )
    assert ann.status_code == 200
    assert ann.headers["content-type"] == "image/png"
    assert ann.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Walk-forward ML regime endpoint
    ml = client.post("/api/v1/quant/ml-regime", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"})
    assert ml.status_code == 200
    body = ml.json()
    assert 0.0 <= body["out_of_sample_accuracy"] <= 1.0
    assert 0.0 <= body["out_of_sample_brier_score"] <= 1.0
    assert 0.0 <= body["next_bar_bull_probability"] <= 1.0
    assert body["signal_bias"] in ("bullish_tilt", "bearish_tilt", "neutral_wait")
