# Security

This describes what the code does and what it does not. No outside party has tested it. Each kind of attack, what
stands against it, and the test that proves it are in [THREAT_MODEL.md](security/THREAT_MODEL.md). What comes in, goes
out, and is kept is in [DATA_FLOW_AND_TRUST_BOUNDARIES.md](DATA_FLOW_AND_TRUST_BOUNDARIES.md).

## Signing in

- Passwords are hashed with Argon2id (64 MiB, 2 passes). New ones need 12 characters and are refused when they are
  among the first an attacker would try or contain your email name.
- A sign-in is a token signed with `APEX_SECRET_KEY` that expires (8 hours by default). The browser gets it as an
  `HttpOnly`, `SameSite=Strict` cookie, marked `Secure` over HTTPS and always in staging and production.
- A change made with the cookie also needs a header the page sends and a matching origin, which stops other sites
  from making requests for you.
- Wrong passwords are limited per address and per account at that address. An account is never locked for everyone,
  so nobody can lock you out by guessing.
- "Sign out everywhere" and changing the password end every other session.
- The first account, which becomes the administrator, can be made only at the computer that runs the server.

## Permissions

| Role | Permissions |
|---|---|
| viewer | `read`, `manage` |
| trader | `read`, `analyze`, `demo`, `manage`, `broker` |
| admin | all, including `admin` |

API keys (`jrv_…`) are stored only as SHA-256 hashes, shown once, can expire, and can be revoked at once. A key can
hold `read`, `analyze`, and `demo`, never more than its owner has, and never `manage` or `admin`. Every route that is
not public declares one permission, and a test fails if a new route does not.

The connection for the Claude app and other AI apps works through such a key and has no tool that places, changes, or
closes an order; a test records every route its tools call. Its file holds no key: the Claude app asks for the key and
keeps it. The file is given only to someone signed in at the computer itself, and the key is sent without encryption
only inside that computer. The desktop companion gets a key of its own by a code that is shown on the screen, works
once, and lasts a few minutes.

## Requests and uploads

- Per-caller rate limit (120 a minute by default) and body size limits. One person has at most 24 live price
  connections, and a live connection takes only small messages.
- On your own computer the server answers only to its own addresses (`127.0.0.1`, `localhost`). A website that points
  its own name at your computer gets an error. On a server, set `APEX_ALLOWED_HOSTS`. No other website may call the
  server unless you list it in `APEX_CORS_ORIGINS`.
- Strict content security policy (`default-src 'none'`), `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, and HSTS
  over HTTPS. The page loads nothing from other sites.
- `X-Forwarded-For` is believed only from proxies listed in `APEX_TRUSTED_PROXIES`.
- Screenshots are checked by their first bytes (PNG, JPEG, WebP), size, and pixel count, then stored encrypted with
  AES-256-GCM bound to their id, under a generated file name.
- Text read from pictures and news is treated as data: hidden characters and instruction-like phrases are removed
  before it can reach a model.
- The application calls only fixed hosts: its price sources, the official news publishers, the brokers, and the AI
  providers. It refuses redirects from price sources, publishers, and brokers, and has no feature that fetches a web
  address a user supplies. (The Ollama address is the operator's.)

## Records

Every consequential action is written to an audit log in which each entry hashes the one before it and is signed
with a key derived from `APEX_SECRET_KEY`. `GET /api/v1/audit/verify` recomputes it. A change or a deletion in the
middle is detected. It cannot detect removal of the newest entries, so keep backups. After the secret key is changed,
older entries are reported as signed with another key.

Every request, agent run, and order has a reference. An administrator can follow its steps on the System page.
Secrets are removed from those steps and from log lines.

The database is copied once a day into the `backups` folder of your data, and before every upgrade. A copy holds what
the database held, so a deleted account is in the copies until newer ones have replaced them.
[OPERATIONS.md](OPERATIONS.md) says how many are kept and how to restore one.

Packages are installed from lists with exact versions and SHA-256 checksums, so a package that was changed on the way is
refused. `GET /api/v1/security/sbom` lists every installed one.

## Trading safety

Real orders are off until the operator and the owner of the account have both allowed them, and a person confirms each
one: see [LIVE_EXECUTION_POLICY.md](LIVE_EXECUTION_POLICY.md). Agents, strategies, AI apps, and API keys cannot place
one. The permission `broker`, which connects accounts and confirms orders, is never given to a key.

- An authenticator app (six-digit codes, RFC 6238) can be set up in the settings. It is needed for the permission to
  trade real money. Once it is set up, looser risk limits and turning off an emergency stop ask for it too. A code works
  once, and wrong codes are limited like wrong passwords.
- Broker keys and tokens are encrypted with AES-256-GCM, bound to their account, and never returned or logged. A broker
  password is never asked for.
- Broker connections go only to the fixed hosts of the four brokers, refuse redirects, and send an order only with a
  signed permit that works once.

## Checks that run on every change

`scripts/security_scan.py` (tracked secrets and live-trading lock), `bandit`, `pip-audit`, `ruff`, `mypy`, and the
test suite, including tests of the permissions, the upload guard, the cookie rules, and the risk layer. One advisory
is ignored: Pillow CVE-2026-137940, a crash in `ImageMath` integer division fed by a crafted TIFF. This application
never calls `ImageMath` and does not accept TIFF files, and a test fails if `ImageMath` is ever used. No fixed release
existed on 28 December 2026.

## Not there yet

- The sign-in itself has no second factor, there is no email verification, and no password reset by email (an
  administrator resets with `python -m scripts.manage_users reset-password`).
- Rate limits and lockouts are counted per server process.
- TLS is not built in: put a reverse proxy or a host's HTTPS in front before opening the server to a network.
- Secrets come from environment variables; there is no key management service or automatic rotation.
- No external security review or penetration test.

Please report a problem privately to the repository owner rather than in a public issue.
