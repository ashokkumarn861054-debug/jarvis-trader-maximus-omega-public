# Security Architecture & Audit Report — JARVIS TRADER MAXIMUS OMEGA 4.2.0

## 1. Cryptographic Controls (`core/security/crypto.py`)
- **Password Hashing**: Argon2id (`time_cost=2`, `memory_cost=65536`, `parallelism=2`, 32-byte hash, 16-byte salt).
- **Private Screenshot Storage**: AES-256-GCM authenticated encryption at rest with 96-bit random nonce and `screenshot_id` bound as Additional Authenticated Data (AAD).
- **Release Integrity**: SHA-256 manifests (`SHA256SUMS.txt`) signed with Ed25519 (`SHA256SUMS.txt.sig`) and accompanied by `release_ed25519_public.pem`.
- **Session Tokens**: HMAC-SHA256 signed URL-safe tokens with enforced expiration (`exp`) and constant-time digest comparison (`hmac.compare_digest`).
- **API Keys**: SHA-256 hashed at rest (`api_keys.key_hash`); plaintext key is shown once at creation and revocable immediately via `DELETE /api/v1/keys/{key_id}`.

## 2. Input, Network, Broker & AI Defenses
- **Upload Validation**: Strict magic-byte verification (`PNG`, `JPEG`, `WebP`), Pillow decode verification, size cap (`10 MB` default), and `safe_join_path()` path-traversal rejection.
- **Prompt-Injection Defense**: `sanitize_untrusted_text()` redacts embedded instruction-override directives from OCR text; `verify_narrative_evidence()` detects ungrounded numbers in AI narratives and downgrades to `WAIT`.
- **SSRF Protection**: `validate_outbound_url()` blocks loopback, private RFC-1918, link-local, metadata (`169.254.169.254`), non-HTTP(S) schemes, and optional host allowlists.
- **Fail-Closed Broker Safety**: `live_trading_enabled: Literal[False] = False` is immutable in `Settings`; `OandaPracticeAdapter` refuses `api-fxtrade.oanda.com` at construction time.
- **Tamper-Evident Audit Chain**: SHA-256 hash-chained `audit_logs` table verifiable via `GET /api/v1/audit/verify`.

## 3. Automated Security & Dependency Audit Results (Mission 041)
- **Secret Scan (`scripts/security_scan.py`)**: **PASS** (`tracked_secrets=0`, `live_trading_enabled=False`, `0` TODOs/placeholders).
- **Dependency Audit (`pip-audit --local`)**: Executed in sandbox container OS; flagged pre-installed Debian system packages (notably `cryptography 38.0.4`, `h11 0.14.0`, `certifi 2026.1.4`, `dnspython 2.3.0`). **Remediation applied**: raised minimum safe floors in `requirements.txt` and `pyproject.toml` (`cryptography>=44.0.0`, `h11>=0.16.0`, `certifi>=2026.10.18`) so clean production Docker/venv builds install patched releases.
