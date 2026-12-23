# JARVIS TRADER — MAXIMUS OMEGA 2.0

A modular, security-first, multimodal AI trading intelligence and demo-trading platform built on Python 3.11+, FastAPI, OpenCV, Tesseract OCR, NumPy/Pandas, SQLAlchemy 2.0, and a responsive browser-based workstation UI.

> **Safety Notice:** Real-money live trading is permanently disabled (`live_trading_enabled = false`) and locked in configuration and the Independent Risk Authority. All execution is demo/paper-only.

## Architecture Overview

- **Multimodal Screenshot Intelligence (`services/vision`, `services/ocr`)**: OpenCV quality/region/candle/Hough-line analysis + Tesseract OCR with prompt-injection sanitization and AES-256-GCM encrypted private storage.
- **Deterministic Quantitative & Market Structure Engines (`services/quantitative`, `services/market_structure`)**: EMA, SMA, Wilder RSI, MACD, ATR, Bollinger Bands, Stochastic, volume/momentum/volatility, pivot S/R, candle patterns, HH/HL/LH/LL, BOS, CHoCH, liquidity sweeps, supply/demand zones, and Fair Value Gaps (zero lookahead).
- **23-Field Trade Decision Engine (`services/intelligence`)**: Strict separation of visual facts, OCR text, verified market data, deterministic calculations, and AI interpretations. Defaults to `WAIT` or `NO TRADE` whenever evidence is insufficient.
- **Provider-Independent AI Gateway (`services/ai_gateway`)**: Pluggable adapters (deterministic local default + OpenAI/Anthropic/Gemini stubs that honestly report missing credentials) with circuit breaker, budget caps, and prompt versioning.
- **Multi-Market Infrastructure (`adapters/forex`, `services/market_data`)**: Forex-first validated registry (7 major pairs) with staleness enforcement and honest provenance tagging.
- **Independent Risk Authority & Demo Execution (`services/risk`, `services/execution`)**: Deterministic risk gatekeeper (2% max risk/trade, 5% max daily loss, exposure/position limits, mandatory stop-loss, idempotency, kill switch) + spread/slippage/commission paper fill model + hash-chained audit trail.
- **Durable Monitoring & Backtesting (`services/monitoring`, `services/research`)**: Database-backed monitor rules with restart recovery + zero-lookahead in-sample/out-of-sample/walk-forward backtester.
- **Web Workstation (`apps/web/index.html`)**: Dark-mode trading workstation served directly by FastAPI at `/`.

## Quick Start

```bash
pip install -r requirements.txt
uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser (API docs at `/api/docs`).

## Verification

```bash
ruff check .
mypy core services adapters infrastructure apps
pytest -v
```
