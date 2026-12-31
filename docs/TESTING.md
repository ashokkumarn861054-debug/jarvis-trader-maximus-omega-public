# Testing

```bash
python scripts/verify.py    # everything below with one command, in parallel; about four minutes on four cores
pytest                      # all tests; PostgreSQL tests are skipped without a server
APEX_TEST_POSTGRES_URL=postgresql+psycopg://postgres@127.0.0.1:5432/postgres APEX_REQUIRE_BROWSER=1 pytest
pytest -m L0                # rules and calculations only, about two minutes
pytest -m "not browser"     # without the browser test
pytest --cov --cov-report=term-missing
```

`verify.py` prints one line for each check and says "not run" for a check that this computer cannot do. It adds up the
parallel parts and fails when they are not every test there is. `--static` leaves the tests out, and `--report FILE`
writes the results as JSON. One part alone is `pytest --part 2/4`.

No test needs a network, a key, or an account. Markets, clocks, and price sources are scripted, so results repeat.
The results of the last build are in [VERIFICATION_REPORT.md](VERIFICATION_REPORT.md).

## What a passing test proves

| Level | Meaning | Where |
|---|---|---|
| L0 | Rules and calculations on their own, and checks of the files | `pytest -m L0`, and the static checks |
| L1 | Parts working together, with labeled stand-ins for prices, brokers, AI models, and clocks | `pytest -m L1` |
| L2 | A provider's practice or sandbox account | Not reached. It needs your account ([BROKERS.md](BROKERS.md)) |
| L3 | Real outside services, reading only | `python scripts/check_sources.py`, which you start yourself |
| L4 | A real order with real money | Never done |

Every automated test carries its level, from [`tests/levels.py`](../tests/levels.py). A stand-in shows that our side is
right and says nothing about the real service, so no automated test counts as more than L1.

## What the folders check

| Folder | Level | What it covers |
|---|---|---|
| `tests/agents` | L0 | Every agent: its own behavior, the contract each must keep, and what it says without data. Two files run the whole team (L1) |
| `tests/quant` | L0 | Indicators, statistics, volatility, portfolio, and model code against known answers and reference libraries; drawn charts read back and compared with their prices |
| `tests/strategy` | L0 | Back-test rules, costs, validation, look-ahead checks, saved strategies, and paper trials |
| `tests/risk` | L0 | Every risk limit, both ways, and attempts to get round the layer |
| `tests/security` | L0 | Settings, cryptography, guards, secrets in logs, the upload path, and permissions |
| `tests/release` | L0 | The generated documents, links between them, the scanner, packages, backups, the start file. The whole journey is L1 |
| `tests/data` | L1 | Price cleaning, quality, and quarantine; sources against recorded answers; calendars, news, storage, databases, findings, trace |
| `tests/execution` | L1 | Fills, charges, the paper account, and the ledger |
| `tests/gateway` | L1 | Real orders with a pretend broker: permissions, confirmation, every order state, unclear answers, emergency stop, comparison |
| `tests/brokers` | L1 | Upstox, Zerodha, Alpaca, and OANDA against the message shapes in their documentation |
| `tests/api` | L1 | Every route over HTTP and live connections, permissions, hostile input, and errors |
| `tests/ai` | L1 | Model adapters against documented shapes, the budget, and the answer checker |
| `tests/council` | L1 | The four identities, their evidence, disagreement, and what no model may do |
| `tests/companion` | L1 | The desktop companion: pairing, what it may ask, tray, start with Windows, voice, reconnecting, drawing |
| `tests/integration` | L1 | Alerts and the background jobs |
| `tests/browser` | L1 | The workstation in Chromium: sign-in, trading, brokers, agents, council, voice, news, system |

[`tests/MIGRATION.md`](../tests/MIGRATION.md) shows where each test of the earlier release went.

## Other checks

`ruff format --check`, `ruff check`, `mypy`, `bandit`, `pip-audit`, `python scripts/security_scan.py`, migrations up and
down, `python scripts/live_smoke_test.py`, `python scripts/stress_test.py`, `python scripts/benchmark.py`, and
`python scripts/measure_pc.py`. The GitHub workflow runs the first group, the tests with PostgreSQL and the browser, the
smoke test, and a container build on every push to a `claude/**` or `feat/**` branch and on pull requests to `main`. A
second job on Windows, with the newest Python, starts `start.bat` twice, uses the installed application through the
connection for the Claude app, draws and measures the desktop companion, measures the server with two cores, and runs
the tests that need no PostgreSQL or browser.

## What is not tested

- Any order with a real broker, a practice account, or a sandbox.
- A call to a real AI model.
- The price services in the automated tests, which use answers in each provider's format. `check_sources.py` asks the
  real ones.
- Weeks of continuous running, very large data volumes, or many users at once.
- Browsers other than Chromium, phones, macOS, and Windows on a home computer.
- An external security review.
