# Deployment, Installation, Migration & Recovery Guide — v4.3.0

## 1. Local Installation & Startup
```bash
git clone jarvis-trader-omega-4.3.0.bundle jarvis-trader-maximus-omega
cd jarvis-trader-maximus-omega
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python3 -m alembic upgrade head
uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` (OpenAPI docs at `/api/docs`, health at `/api/v1/health`, readiness at `/api/v1/ready`, Prometheus metrics at `/api/v1/metrics`).

## 2. Database Migrations (Alembic)
- Upgrade to latest schema: `JARVIS_DATABASE_URL=<url> python3 -m alembic upgrade head`
- Rollback schema: `JARVIS_DATABASE_URL=<url> python3 -m alembic downgrade base`
- Supports both PostgreSQL (`postgresql+psycopg://...`) and SQLite (`sqlite:///...`).

## 3. Docker & Managed Cloud Deployment
- **Docker Compose**: `docker compose -f infrastructure/docker/docker-compose.yml up --build` (API + PostgreSQL 16 + Redis 7).
- **Managed Cloud (Render)**: Push repository to GitHub (`git push -u origin main --tags`) and deploy `infrastructure/cloud/render.yaml`.
- **Required Production Secrets**: Set `JARVIS_SECRET_KEY` (>=32 chars), `JARVIS_ENCRYPTION_KEY_B64` (base64 of 32 random bytes), and `JARVIS_DATABASE_URL` in your managed secret store. Leave `JARVIS_LIVE_TRADING_ENABLED=false`.

## 4. Backup, Recovery & Rollback
1. **Database Backup**: Snapshot PostgreSQL daily (or copy SQLite file) and record `sha256sum <backup>`.
2. **Verification**: Verify SHA-256 before restore and verify `GET /api/v1/audit/verify` returns `audit_chain_valid: true`.
3. **Application Rollback**: Redeploy previous signed Git tag (`v3.7.0`, `v3.6.0`, etc.) verified via `SHA256SUMS.txt` and `release_ed25519_public.pem`.
