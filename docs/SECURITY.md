# Security Architecture & Audit Report — JARVIS TRADER MAXIMUS OMEGA 4.0.0

## 1. Cryptographic Controls (`core/security/crypto.py`)
- **Password Hashing**: Argon2id (`time_cost=2`, `memory_cost=65536`, `parallelism=2`, 32-byte hash, 16-byte salt).
- **Private Screenshot Storage**: AES-256-GCM authenticated encryption at rest with 96-bit random nonce and `screenshot_id` bound as Additional Authenticated Data (AAD).
- **Release Integrity**: SHA-256 manifests (`SHA256SUMS.txt`) signed with Ed25519 (`SHA256SUMS.txt.sig`) and accompanied by `release_ed25519_public.pem`.
- **Session Tokens**: HMAC-SHA256 signed URL-safe tokens with enforced expiration (`exp`) and constant-time digest comparison (`hmac.compare_digest`).
- **API Keys**: SHA-256 hashed at rest (`api_keys.key_hash`); plaintext key is shown once at creation and revocable immediately via `DELETE /api/v1/keys/{key_id}`.

## 2. Input, Network & AI Defenses (`core/security/guards.py`)
- **Upload Validation**: Strict magic-byte verification (`PNG`, `JPEG`, `WebP`), Pillow decode verification, size cap (`10 MB` default), and `safe_join_path()` path-traversal rejection.
- **Prompt-Injection Defense**: `sanitize_untrusted_text()` redacts embedded instruction-override directives from OCR text; `verify_narrative_evidence()` detects ungrounded numbers in AI narratives and downgrades to `WAIT`.
- **SSRF Protection**: `validate_outbound_url()` blocks loopback, private RFC-1918, link-local, metadata (`169.254.169.254`), non-HTTP(S) schemes, and optional host allowlists.
- **HTTP Hardening**: Sliding-window rate limiter (HTTP 429), restricted CORS origins, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, and strict `Content-Security-Policy`.
- **Immutable Safety Lock**: `live_trading_enabled: Literal[False] = False` enforced in `Settings`, `IndependentRiskAuthority`, `AutonomousTradingAgent`, and `LiveExecutionBoundary`.
- **Tamper-Evident Audit Chain**: SHA-256 hash-chained `audit_logs` table verifiable via `GET /api/v1/audit/verify`.

## 3. Automated Security Verification
- `scripts/security_scan.py`: Verified `tracked_secrets=0`, `live_trading_enabled=False`.
- `tests/security/test_crypto_and_guards.py` + Hypothesis AES-256-GCM round-trip property tests: **100% PASS**.
- Dependency vulnerability audit: Executed via `pip-audit` against project dependencies (results recorded in `TEST_REPORT.md`).
