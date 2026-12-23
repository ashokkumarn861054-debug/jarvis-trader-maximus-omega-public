# JARVIS TRADER — MAXIMUS OMEGA 3.5.0

A modular, security-first, multimodal AI trading intelligence and paper-trading platform built on Python 3.11+, FastAPI, OpenCV, Tesseract OCR, NumPy/Pandas/SciPy, SQLAlchemy 2.0 + Alembic, and a 9-tab responsive browser workstation UI.

> **Immutable Safety Lock:** Real-money live trading is permanently disabled (`live_trading_enabled = false`) across configuration, the Independent Risk Authority, and the fail-closed Live Execution Boundary.

## Core Subsystems

- **Multimodal Screenshot Intelligence & Visual Annotator (`services/vision`, `services/ocr`)**: OpenCV quality/region/candle/Hough-line analysis, annotated PNG export (`POST /api/v1/screenshots/annotate`), Tesseract OCR with prompt-injection sanitization, and AES-256-GCM encrypted private storage.
- **8-Layer Market Intelligence & Advanced Quantitative Engine (`services/quantitative`, `services/market_structure`, `services/intelligence`)**: SMA, EMA, WMA, Wilder RSI, MACD, ATR, ADX, Bollinger Bands, Stochastic, VWAP, Fibonacci levels, Order Blocks, HH/HL/LH/LL, BOS, CHoCH, Liquidity Sweeps, Fair Value Gaps, Garman-Klass/EWMA volatility, Hurst R/S exponent, Bayesian Beta-Binomial posterior, and 3-way temporal walk-forward L2 logistic ML regime classifier with baseline comparison, Precision/Recall/F1, and drift detection.
- **10-Specialist Autonomous Agent Orchestrator (`services/agents`)**: Bounded multi-specialist coordination with contradiction detection, least-privilege RBAC, and mandatory human approval gate.
- **AI Reasoning Gateway (`services/ai_gateway`)**: Capability-aware MoE router, cosine-similarity SemanticCache (~417x hit speedup), Playbook RAG, Hallucination & Evidence Verification Gate, calibration tracker, and HTTPX adapters for OpenAI, Anthropic, Gemini, Ollama, and deterministic local fallback.
- **Multi-Market Data, News & Paper Trading (`services/market_data`, `services/news`, `services/risk`, `services/execution`)**: Forex-first validated registry, Twelve Data & Alpha Vantage adapters with circuit breakers, provider diagnostics, news deduplication & event-risk warnings, Independent Risk Authority, and full paper trading lifecycle (configurable balance, partial closes, unrealized/realized P&L, equity curve, analytics, hash-chained audit trail).
- **9-Tab Trading Workstation (`apps/web/index.html`)**: Served directly by FastAPI at `/` with OpenAPI docs at `/api/docs`.

## Quick Start & Verification

```bash
pip install -r requirements.txt
python3 -m alembic upgrade head
uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```

```bash
ruff format --check .
ruff check .
mypy core services adapters infrastructure apps
PYTHONPATH=. python3 scripts/security_scan.py
pytest -v --cov=core --cov=services --cov=adapters --cov=infrastructure --cov=apps
PYTHONPATH=. python3 scripts/live_smoke_test.py
```
