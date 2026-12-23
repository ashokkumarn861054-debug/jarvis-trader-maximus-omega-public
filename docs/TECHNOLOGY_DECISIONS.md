# Technology Selection Matrix, Benchmarks & Threat Model (v2.1.0)

## 1. Advanced Engineering Selection Matrix (Section 11)

| Subsystem | Selected Technology | Alternatives Considered | Measured Benefit | Cost & Complexity | Documented Limitations |
| :--- | :--- | :--- | :--- | :--- | :--- |
| API & Async Runtime | **FastAPI + Uvicorn + WebSockets** | Django, Flask, separate microservices | Low-overhead async HTTP + native WebSockets; single-process deployable | Zero extra infra; low RAM | Single-node in-process event bus; horizontal scale requires Redis pub/sub |
| Quantitative & Stats | **NumPy + Pandas + SciPy (SLSQP/Beta)** | Pure Python loops, PyTorch | 200-bar indicators p50 **5.74 ms**; 1,000-path Monte Carlo p50 **0.63 ms**; 4-pair portfolio opt p50 **0.65 ms** | Lightweight CPU-only; no GPU/CUDA needed | Fixture OHLCV does not capture real broker tick microstructure or news gaps |
| Vision & OCR | **OpenCV + Pillow + Tesseract 5** | Cloud-only Vision APIs, EasyOCR/PyTorch | Offline deterministic preprocessing + OCR + candle/Hough detection; zero API cost | Low RAM; no GPU required | Degraded OCR accuracy on heavily compressed or non-standard chart fonts (handled via WAIT/NO TRADE) |
| AI Orchestration | **Capability-Aware MoE Router + Semantic Cache + Playbook RAG + Hallucination Gate** | LangChain monolith, uncached single-provider calls | 8-layer intelligence miss p50 **16.69 ms** vs semantic cache hit p50 **0.04 ms** (~417x speedup) | Zero external vector DB needed at current scale | Hashed n-gram embeddings are lexical/approximate; swap in dense neural embeddings if playbook corpus exceeds ~10k docs |
| Security & Integrity | **Argon2id + AES-256-GCM + Ed25519 + SHA-256 hash chain + CycloneDX-Lite SBOM** | bcrypt, plain SHA-256 passwords, unencrypted disk uploads | Memory-hard password hashing, authenticated encryption with AAD, tamper-evident audit logs | Standard Python `argon2-cffi` & `cryptography` | Requires managed KMS/secret rotation in production cloud deployment |
| Test Engineering | **Pytest + Hypothesis (property-based) + Chaos/Fault Injection + Coverage** | Unit-only mocks | **30/30 tests passing, 90% coverage** across 2,551 statements; invariants verified on randomized inputs | Fast CI (~22s including Hypothesis shrinking) | Green tests verify software/math/risk correctness, not future market profitability |

## 2. Threat Model Summary (Section 7)

- **Untrusted Chart Uploads**: Mitigated via strict magic-byte MIME verification (`PNG`/`JPEG`/`WebP`), max upload size enforcement, Pillow decode verification, path-traversal blocking (`safe_join_path`), and AES-256-GCM encryption at rest.
- **Prompt Injection in Screenshots**: Mitigated via `sanitize_untrusted_text()` redacting instruction-override directives before reasoning, plus `verify_narrative_evidence()` flagging ungrounded numerical claims.
- **Autonomous Agent Privilege Escalation**: Mitigated via `AutonomousTradingAgent` least-privilege RBAC (`ALLOWED_AGENT_PERMISSIONS`), mandatory `AWAIT_HUMAN_APPROVAL` gate, `IndependentRiskAuthority`, and hard-typed `live_trading_enabled: Literal[False] = False`.
- **Network / API Abuse**: Mitigated via sliding-window rate limiting, SSRF private/loopback/metadata IP blocking, strict CORS allowlists, CSP/X-Frame-Options/nosniff headers, and expiring HMAC-SHA256 tokens.
