# Architecture & Operational Documentation

## 1. Architectural Decisions (ADR-001)

- **Modular Monolith over Microservices**: All domain services (`vision`, `ocr`, `ai_gateway`, `quantitative`, `market_structure`, `intelligence`, `market_data`, `risk`, `execution`, `monitoring`, `research`) live as cleanly separated Python packages injected via `AppContainer` in `apps/api/main.py`. This keeps memory footprint low and cloud deployment simple while preserving strict boundaries.
- **Deterministic Core, Pluggable AI**: All arithmetic (indicators, swing structure, position sizing, risk/reward, backtesting, risk limits) executes in deterministic Python/NumPy/Pandas. The AI Gateway only synthesizes explanations/scenarios and degrades gracefully to `DeterministicLocalAdapter` when external credentials are absent.
- **Single-Origin Web Workstation**: `apps/web/index.html` is served directly by FastAPI with strict Content-Security-Policy and security headers, eliminating cross-origin deployment friction for zero-install browser usage.

## 2. Security Controls

- **Passwords**: Argon2id (`time_cost=2, memory_cost=65536, parallelism=2`).
- **Sessions**: HMAC-SHA256 signed expiring Bearer tokens.
- **Private Screenshot Storage**: AES-256-GCM authenticated encryption at rest with `screenshot_id` as AAD; strict magic-byte validation (`PNG`, `JPEG`, `WebP`) and path-traversal rejection.
- **Prompt Injection Defense**: All OCR-extracted text passes through `sanitize_untrusted_text()` before inspection; embedded directives are redacted and logged.
- **Immutable Safety Lock**: `live_trading_enabled` is hard-typed `Literal[False]` in `Settings` and rejected at startup if `JARVIS_LIVE_TRADING_ENABLED=true`.
- **Audit Integrity**: Every auth, screenshot analysis, risk rejection, demo fill/close, kill-switch toggle, and monitor trigger is appended to a SHA-256 hash-chained `audit_logs` table verifiable via `GET /api/v1/audit/verify`.

## 3. Managed Cloud Deployment & Cost Estimate

- **Blueprint**: `infrastructure/cloud/render.yaml` (Docker web service + managed PostgreSQL) and `infrastructure/docker/docker-compose.yml`.
- **Estimated Starter Hosting Cost** (user authorization required before provisioning):
  - Starter Web Service (512 MB–1 GB RAM): ~\$7/month
  - Managed PostgreSQL Starter: ~\$7/month
  - Optional AI / Market Data APIs: Pay-as-you-go (zero cost with `deterministic_local` + fixture feed)
- **Rollback & Backup**: Use managed PostgreSQL daily snapshots + Git release tags (`v2.0.0`) verified by SHA-256 checksums and Ed25519 signatures.
