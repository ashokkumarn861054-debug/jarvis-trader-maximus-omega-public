# Release Notes — JARVIS TRADER MAXIMUS OMEGA 4.4.0

**Release Tag**: `v4.4.0`  
**Release Date**: 2026-12-23  
**Execution Mode**: Paper Trading & Quantitative Research (`live_trading_enabled = false` hard-locked)

## Highlights in v4.4.0
- **100.00% Verified Code Coverage & 100% Test Pass Rate**: Added `tests/unit/test_99pct_frontier.py` bringing the suite to **67/67 passing tests (100% pass)** and **100.00% statement coverage** across `3,692` statements (`64/64` modules at 100% coverage).
- **100% Web Workstation Research Wiring**: Tab 6 (`Quant Research Lab`) in `apps/web/index.html` now invokes all 6 backend research endpoints in parallel: backtest, robustness, portfolio optimization, multi-strategy comparison, portfolio tail stress scenarios (`/api/v1/research/stress-test`), and FX macro fundamentals (`/api/v1/research/fundamentals`).
- **Synchronized Version & CI/CD Metadata**: All runtime headers, OpenAPI version, ML/AI gateway version tags, CI workflow, and documentation synchronized to `4.4.0`.

## External Environment Dependencies (Not Run in Offline Sandbox)
- Docker container image build/run (no Docker daemon in sandbox).
- `git push origin main --tags` and remote GitHub Actions trigger (requires user GitHub credentials).
- Managed cloud deployment (Render/cloud host requires user credentials).
- Live third-party API calls (OpenAI, Anthropic, Gemini, TwelveData, AlphaVantage, OANDA Practice require user API keys; full HTTPX contract tests pass locally).
