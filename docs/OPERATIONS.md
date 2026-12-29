# Operations

## Monitoring

| What | Where |
|---|---|
| Is it working | `GET /api/v1/health` (public): database, audit chain, worker |
| Ready for requests | `GET /api/v1/ready`: 200 or 503 |
| Parts, jobs, sources, slow routes | System page, or `GET /api/v1/system/status` |
| Metrics for Prometheus | `GET /api/v1/metrics`; outside development needs `APEX_METRICS_TOKEN` as a bearer token |
| Logs | Standard output; JSON lines in staging and production, secrets removed |
| Audit | `GET /api/v1/audit/verify` and `GET /api/v1/audit/logs` |

Useful metrics: `http_request_duration_ms`, `http_rate_limited_total`, `market_data_failures_total`,
`market_data_unavailable_total`, `job_runs_total`, `agent_runs_total`, `ai_calls_total`, `audit_chain_valid`, and
`heavy_work_refused_total`.

## Backup and restore

```bash
python -m scripts.backup create --include-keys          # writes ./backups/apex-backup-<time>.tar.gz
python -m scripts.backup restore backups/<file> --replace   # stop the application first
```

The archive holds the database, the encrypted pictures, and with `--include-keys` the keys, so keep it as carefully as
the keys. Without the encryption key, restored pictures cannot be read. PostgreSQL needs `pg_dump` and `psql`
installed. Try a restore on a spare folder before you depend on it.

For recovery after losing a machine: install the same version, restore the archive (or the PostgreSQL dump), set the
same `APEX_SECRET_KEY` and `APEX_ENCRYPTION_KEY_B64`, and start. Schedule the backup yourself (cron or Task
Scheduler); the application does not.

## Upgrading

1. Read the [change log](../CHANGELOG.md).
2. Back up.
3. Get the new code, then `pip install -r requirements.txt` (or rebuild the image). With the start file, unpack the
   new version and start it: it installs what changed, upgrades the database, and finds your data.
4. `python -m scripts.migrate` (the container does this itself).
5. Start, and check `/api/v1/health`.

Upgrading from the earlier release keeps your accounts and paper history: the second migration adds to the first
release's tables. Every old paper order is labelled simulated, because the earlier release made its prices up. A test
upgrades a database from the old schema.

**From 4.4 to 5.0 with Docker:** the database, its user, and the volumes got new names with the application, so the new
containers start empty. Copy the database before you remove the old ones (not tried on a real installation):

```bash
docker compose exec -T postgres pg_dump -U jarvis --no-owner --clean --if-exists jarvis > old.sql   # old folder
docker compose up -d postgres                                                                       # new folder
docker compose exec -T postgres psql -U apex apex < old.sql
docker run --rm -v OLD_jarvis_data:/from -v NEW_apex_data:/to alpine cp -a /from/. /to/             # the pictures
```

Everywhere else nothing has to be copied: the old folder, database file, and settings are found by their old names.

To go back, restore the backup made in step 2. `alembic downgrade` exists, but it drops what the newer version added.

## Troubleshooting

| Problem | What to do |
|---|---|
| "APEX_SECRET_KEY is required" | You set `APEX_ENV` to staging or production. Set the two secrets ([DEPLOYMENT.md](DEPLOYMENT.md)). |
| "The database schema is … Run: python -m scripts.migrate" | Run it, then start. |
| Port already in use | Set `APEX_PORT`. |
| "Registration is closed" | Create the account with `python -m scripts.manage_users create EMAIL`. |
| Forgotten password | `python -m scripts.manage_users reset-password EMAIL`. |
| "Too many failed sign-ins" | Wait 15 minutes. |
| No price for an instrument | The message names each source and why it failed. Set a key or `APEX_UPSTOX_PRIVATE_USE_ACK`, or import a file. See the System page. |
| A price is marked stale or end of day | The market is closed, or the source is behind. Orders wait or are refused rather than filled on an old price. |
| Screenshot text is not read | Install Tesseract; the result says `unavailable` without it. |
| "This password is one of the first that attackers try" | Use several unrelated words. |
| Audit chain reported invalid | Something changed the database outside the application. Restore from a backup and find out what. |
| 429 answers | The rate limit was reached; wait, or raise `APEX_RATE_LIMIT_PER_MINUTE`. |
