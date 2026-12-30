# Configuration

Everything is set with environment variables, all starting with `APEX_`. On your own computer none is required.

Put lines of `NAME=value` in a file called `.env`. The application uses the first of these that exists: the file named
in `APEX_ENV_FILE`, `.env` in the folder you start from, or `.apex-quantum/.env` in your user folder, which the start
file makes. A variable that is already set in the environment wins over the file. `.env` is ignored by git.
[`.env.example`](../.env.example) is a starting point.

Before version 5 the names began with `JARVIS_`. Those are still understood: `JARVIS_X` counts as `APEX_X` unless both
are set, and then the new name wins.

## Environments

`APEX_ENV` is `development` (the default), `test`, `staging`, or `production`.

- In development, missing secrets are generated once and kept in `data/keys`, so a restart keeps you signed in.
- In staging and production the server refuses to start without real secrets, keeps registration closed, writes JSON
  logs, and does not create tables by itself (`python -m scripts.migrate` does).
- Production also refuses simulated prices.

## Secrets

| Variable | Default | What it is |
|---|---|---|
| `APEX_SECRET_KEY` | generated in development | Signs sessions. At least 32 random characters. `python -c "import secrets; print(secrets.token_hex(32))"` |
| `APEX_ENCRYPTION_KEY_B64` | generated in development | Encrypts stored screenshots (AES-256-GCM): 32 random bytes in base64. `python -c "import base64, os; print(base64.b64encode(os.urandom(32)).decode())"` Keep a copy: without it, stored pictures cannot be read. |

## Server

| Variable | Default | What it is |
|---|---|---|
| `APEX_HOST` | `127.0.0.1` | Address to listen on. `0.0.0.0` opens the server to the network. At home, see [INSTALLATION.md](INSTALLATION.md#open-it-on-your-phone); anywhere else, put HTTPS in front first. |
| `APEX_PORT` | `8000` | Port. In the container image, `PORT` (set by some hosts) wins. |
| `APEX_APP_NAME` | APEX-QUANTUM TRADING SYSTEM | Name shown in the interface and the API documentation. |
| `APEX_CORS_ORIGINS` | none | Other web addresses allowed to call the API from a browser. The application's own pages need none. `*` is refused in staging and production. |
| `APEX_ALLOWED_HOSTS` | this computer | Host names the server answers to. When empty, a server on your own computer (`APEX_ENV=development`) answers to IP addresses, `localhost`, and the computer's name, and refuses any other name, so that no website can pass itself off as this server. In staging and production an empty value means any name: set it. |
| `APEX_TRUSTED_PROXIES` | none | Addresses or networks of reverse proxies whose `X-Forwarded-For` header is believed. |

## Accounts and limits

| Variable | Default | What it is |
|---|---|---|
| `APEX_REGISTRATION_OPEN` | yes in development, no otherwise | Whether people can register themselves. The first account on a server is its administrator. With registration closed, create accounts with `python -m scripts.manage_users create EMAIL`. |
| `APEX_SESSION_TTL_MINUTES` | `480` | How long a sign-in lasts. |
| `APEX_RATE_LIMIT_PER_MINUTE` | `120` | Requests one caller may make each minute, per server process. |
| `APEX_LOGIN_MAX_FAILURES` | `5` | Wrong passwords before sign-in is locked. |
| `APEX_LOGIN_LOCKOUT_SECONDS` | `900` | How long it stays locked. |
| `APEX_MAX_UPLOAD_BYTES` | 10 MB | Largest upload (at most 25 MB). |
| `APEX_MAX_IMAGE_PIXELS` | 40,000,000 | Largest picture, in pixels. |
| `APEX_DATA_RETENTION_DAYS` | `90` | Screenshots, agent runs, AI usage rows, and read notifications are deleted after this many days. |
| `APEX_BACKUPS_KEPT` | `7` | The server writes a backup of a database file every day into `backups` in the data folder and keeps this many. `0` makes none. It does not apply to PostgreSQL. |

## Database and storage

| Variable | Default | What it is |
|---|---|---|
| `APEX_DATA_DIR` | `./data` | Folder for the SQLite database, generated keys, and uploads. The start file sets it to `.apex-quantum/data` in your user folder. |
| `APEX_DATABASE_URL` | SQLite in the data folder | For PostgreSQL: `postgresql://user:password@host:5432/apex` (`postgres://` also works). |
| `APEX_STORAGE_DIR` | `<data dir>/uploads` | Encrypted screenshots. |
| `APEX_AUTO_CREATE_SCHEMA` | yes in development, no otherwise | Create or upgrade tables at start. |

## Prices

See [MARKETS.md](MARKETS.md) for what each source covers and its terms.

| Variable | Default | What it is |
|---|---|---|
| `APEX_UPSTOX_PRIVATE_USE_ACK` | `false` | `true` confirms you hold an Upstox account and use its prices for yourself only. Indian shares and indices need it. Registration then closes after the first account. |
| `APEX_TWELVE_DATA_API_KEY` | none | Twelve Data key. |
| `APEX_ALPHA_VANTAGE_API_KEY` | none | Alpha Vantage key. It also brings news about US shares, coins, and currencies, on an installation with one account. |
| `APEX_NEWS_SOURCES` | `true` | Read the official news feeds of the RBI, SEBI, the US Federal Reserve, the US Bureau of Economic Analysis, the European Central Bank, and the Bank of England. `false` requests nothing. |
| `APEX_MARKET_DATA_PROVIDERS` | `stored,upstox,binance,kraken,coinbase,twelve_data,alpha_vantage,ecb` | Sources, in the order they are tried. |
| `APEX_MARKET_DATA_PROVIDER` | `auto` | One source to try first. `simulated` also switches made-up prices on. |
| `APEX_MARKET_DATA_STALE_SECONDS` | `300` | How old a price may be before it is called stale. |
| `APEX_MARKET_DATA_TIMEOUT_SECONDS` | `8` | How long to wait for a source. |
| `APEX_SIMULATION_ENABLED` | `false` | Made-up prices for trying the screens. Labelled everywhere, never used for a buy or sell view, refused in production. |

## Connection for the Claude app and other AI apps

The connection file from the Settings page sets both. See [MCP.md](MCP.md).

| Variable | Default | What it is |
|---|---|---|
| `APEX_MCP_API_KEY` | none | The API key that `python -m apps.mcp` uses. Make it on the Settings page; reading and analysis are enough. |
| `APEX_MCP_URL` | `http://127.0.0.1:<APEX_PORT>` | Where the application runs. Any address outside this computer must begin with `https://`. |

## AI models

Without a key the assistant uses fixed rules on your computer. A cloud model is billed by its maker per use.
See [AI_MODELS.md](AI_MODELS.md).

| Variable | Default | What it is |
|---|---|---|
| `APEX_AI_PRIMARY_PROVIDER` | `deterministic_local` | `anthropic`, `openai`, `gemini`, or `ollama` to try that one first. Others with a key are fallbacks. |
| `APEX_ANTHROPIC_API_KEY` | none | Anthropic API key. The server reads this variable, not `ANTHROPIC_API_KEY`. |
| `APEX_OPENAI_API_KEY` | none | OpenAI API key. |
| `APEX_GEMINI_API_KEY` | none | Google Gemini API key. |
| `APEX_PERPLEXITY_API_KEY` | none | Perplexity API key. Used only for web research in the AI council. |
| `APEX_ANTHROPIC_MODEL`, `APEX_OPENAI_MODEL`, `APEX_GEMINI_MODEL`, `APEX_PERPLEXITY_MODEL` | by task | Use this model for every task of that provider. |
| `APEX_OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama server. Used only when the primary provider is `ollama`. |
| `APEX_OLLAMA_MODEL` | `llama3.2:3b` | Ollama model. |
| `APEX_AI_DAILY_BUDGET_USD` | `5` | Paid models are not called once this much has been spent today (UTC). |
| `APEX_COUNCIL_MAX_COST_USD` | `0.5` | One session of the AI council never costs more than this. A member that could go over it is left out. |
| `APEX_AI_TIMEOUT_SECONDS` | `60` | How long to wait for a model. |

## Paper account and risk

New accounts get these; an existing account keeps its currency.

| Variable | Default | What it is |
|---|---|---|
| `APEX_PAPER_STARTING_BALANCE` | 1,000,000 (INR) or 10,000 | Starting paper money. |
| `APEX_PAPER_ACCOUNT_CURRENCY` | `INR` in India, else `USD` | Account currency. |
| `APEX_JURISDICTION` | `IN` | Country whose rules decide which instruments can be paper traded. |
| `APEX_RISK_POLICY` | platform defaults | JSON that changes the platform limits, for example `{"max_open_positions": 5}`. See [RISK.md](RISK.md). |

## Background work, logs, and metrics

| Variable | Default | What it is |
|---|---|---|
| `APEX_WORKER_ENABLED` | `true` | Run order checks and alerts inside the web server. Set `false` when you run `python -m apps.worker.main`. |
| `APEX_WORKER_INTERVAL_SECONDS` | `15` | How often open orders and alerts are checked. |
| `APEX_LOG_LEVEL` | `INFO` | Log level. |
| `APEX_LOG_JSON` | yes in staging and production | One JSON object per line. |
| `APEX_METRICS_TOKEN` | none | Bearer token for `/api/v1/metrics` outside development. |

## Real-money orders

Broker accounts are connected on the Brokers page, never in the settings file. These settings are the operator's outer
limits. See [LIVE_EXECUTION_POLICY.md](LIVE_EXECUTION_POLICY.md).

| Variable | Default | What it is |
|---|---|---|
| `APEX_LIVE_TRADING_ENABLED` | no | Lets the owner of a connected account allow real orders for a few hours. It places no order by itself. |
| `APEX_LIVE_MAX_ORDER_VALUE` | `50000` | Largest single real order that anyone may allow, in the account's currency. |
| `APEX_LIVE_MAX_DAY_VALUE` | `200000` | Largest total that one permission may cover, in the account's currency. |

## Used by scripts and tests only

| Variable | Used by | What it is |
|---|---|---|
| `APEX_NEW_PASSWORD` | `scripts.manage_users` | New password, for unattended use. |
| `APEX_RELEASE_KEY` | `scripts/build_release.py` | Path of the private key that signs a release. |
| `APEX_TEST_POSTGRES_URL` | tests | PostgreSQL server for the database tests. |
| `APEX_REQUIRE_BROWSER` | tests | `1` fails the run instead of skipping the browser tests. |
