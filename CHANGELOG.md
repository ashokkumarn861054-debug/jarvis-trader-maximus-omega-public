# Changelog

## [2.0.0] - 2026-12-23
### Added
- Phase 0: Environment-aware configuration with immutable `live_trading_enabled=False`, Argon2id/AES-256-GCM/Ed25519/SHA-256 cryptography, SSRF/path-traversal/prompt-injection/rate-limit guards, SQLAlchemy 2.0 ORM with hash-chained audit logs, GitHub Actions CI, Docker & Render deployment configs.
- Phase 1: OpenCV + Pillow VisionPipeline and Tesseract ChartOCRExtractor with private AES-256-GCM screenshot storage and 5-category evidence separation.
- Phase 2: Deterministic Quantitative Indicators (EMA, SMA, Wilder RSI, MACD, ATR, Bollinger Bands, Stochastic, S/R, candle patterns), Market Structure Engine (HH/HL/LH/LL, BOS, CHoCH, Sweeps, Supply/Demand, FVG), Provider-Independent AI Gateway, and 23-field Trade Decision Engine enforcing WAIT/NO TRADE on insufficient evidence.
- Phase 3: Validated 7-pair Forex registry and staleness-checked MarketDataService with honest provenance tagging.
- Phase 4: Independent deterministic Risk Authority, DemoExecutionEngine with spread/slippage/commission modeling, portfolio accounting, and emergency kill switch.
- Phase 5: Durable database-backed MonitoringService with restart recovery and zero-lookahead walk-forward Backtester.
- Phase 6: FastAPI v1 API, responsive dark-mode Trading Intelligence Workstation UI (`apps/web/index.html`), and 23 automated unit/vision/risk/security/E2E tests.
