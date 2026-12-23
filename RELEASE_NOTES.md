# Release Notes — JARVIS TRADER MAXIMUS OMEGA 4.1.0

## Highlights
- **Complete Strategy Registry & Multi-Strategy Comparison (`services/research/strategy_registry.py`)**: Register, inspect (`GET /api/v1/strategies`), and run out-of-sample risk-adjusted comparisons (`POST /api/v1/strategies/compare`) across `ema_crossover`, `rsi_mean_reversion`, and `breakout_atr`.
- **Complete Reconciled Documentation Suite**: Published dedicated `docs/SECURITY.md`, `docs/DEPLOYMENT.md`, `TEST_REPORT.md`, `RELEASE_NOTES.md`, `PROJECT_COMPLETION_MATRIX.md`, and `FINAL_PROJECT_COMPLETION_REPORT.md`.
- **100% Test Pass Rate & Clean-Room Verified Release**: 57/57 tests passing (~97% total coverage across 61 source modules), `ruff` & `mypy` clean, secret scan clean, live TCP Uvicorn smoke test & 8-worker concurrency stress test passing, plus full clean-room extraction + bundle clone verification.

## Safety & External Dependencies
- Real-money execution remains permanently locked off (`live_trading_enabled = false`).
- External paid AI (OpenAI/Anthropic/Gemini), live market-data (Twelve Data/Alpha Vantage), live news, live broker execution, Docker image build, GitHub remote push, and managed cloud deployment require your credentials/environment.
