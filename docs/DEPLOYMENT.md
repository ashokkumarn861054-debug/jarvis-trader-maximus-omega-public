# Deployment

Deploying costs money and puts your data on someone else's computer, so decide that yourself. Nothing in this
repository deploys anything on its own.

The simplest and safest way to use APEX-QUANTUM is on your own computer ([INSTALLATION.md](INSTALLATION.md)). If you
put it on a server, note that Upstox prices are for your private use only, so keep it to yourself.

## Secrets first

Staging and production refuse to start without these. Keep a copy somewhere safe.

```bash
python -c "import secrets; print(secrets.token_hex(32))"                          # APEX_SECRET_KEY
python -c "import base64, os; print(base64.b64encode(os.urandom(32)).decode())"    # APEX_ENCRYPTION_KEY_B64
```

## One container

```bash
docker build -f infrastructure/docker/Dockerfile -t apex-quantum .
docker run -d --name apex -p 127.0.0.1:8000:8000 -v apex_data:/app/data \
  -e APEX_SECRET_KEY=... -e APEX_ENCRYPTION_KEY_B64=... apex-quantum
docker exec -it apex python -m scripts.manage_users create you@example.com
```

The image runs as an unprivileged user, upgrades the database before starting, and has a health check. Registration
is closed in production, so the last line makes the first account (the administrator).

## With PostgreSQL

`infrastructure/docker/docker-compose.yml` runs the web server, the background worker, and PostgreSQL. Put
`APEX_SECRET_KEY`, `APEX_ENCRYPTION_KEY_B64`, and `POSTGRES_PASSWORD` in a `.env` file next to it, then:

```bash
cd infrastructure/docker
docker compose up -d --build
docker compose exec api python -m scripts.manage_users create you@example.com
```

## HTTPS

The server speaks plain HTTP and listens on this computer only in the Compose file. Put a reverse proxy in front (for
example Caddy or nginx) that holds the certificate, then set `APEX_TRUSTED_PROXIES` to its address and
`APEX_ALLOWED_HOSTS` to your host name. Do not leave the second one out: only with it does the server refuse requests
that reach it under a foreign name. Over HTTPS the page can be installed on a phone or computer as an app; it
keeps the page files for a quick start and never stores prices or other answers.

## Render

`infrastructure/cloud/render.yaml` describes a web service with a 1 GB disk and a PostgreSQL database, both on paid
plans. Check [Render's pricing](https://render.com/pricing) before you create it: applying the blueprint starts
charges. Point Render at that path when you create the blueprint and enter `APEX_ENCRYPTION_KEY_B64` once. A service
with a disk cannot run more than one instance and pauses briefly during each deploy.

## Health and monitoring

`/api/v1/health` (public) reports the database, audit chain, and worker. `/api/v1/ready` answers 503 when requests
cannot be served. [OPERATIONS.md](OPERATIONS.md) covers metrics, backups, restore, and upgrades.

## Scaling

One process serves one person or a small group. With PostgreSQL you can run several web processes and one or more
workers, since jobs take a lease; rate limits are then per process. SQLite is for a single process.

## Cost

The software has no licence fee of its own here. What can cost money: a server or hosting plan, a paid data plan, and
paid AI models (capped by `APEX_AI_DAILY_BUDGET_USD`). Free data tiers have daily limits and are for personal use.

## Checked so far

The image builds in the GitHub workflow. It was run in production mode, and the Compose stack with PostgreSQL was
brought up, in the build container, with images built without the Tesseract packages because the Debian mirror was
blocked there. No deployment to Render or any other host has been made.
