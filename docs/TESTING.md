# Testing

```bash
python scripts/verify.py    # everything below with one command, in parallel; about two minutes on four cores
pytest                      # all tests; PostgreSQL tests are skipped without a server
APEX_TEST_POSTGRES_URL=postgresql+psycopg://postgres@127.0.0.1:5432/postgres APEX_REQUIRE_BROWSER=1 pytest
pytest -m "not browser"     # without the browser test
pytest --cov --cov-report=term-missing
```

`verify.py` prints one line for each check and says "not run" for a check that this computer cannot do. It adds up the
parallel parts and fails when they are not every test there is. `--static` leaves the tests out, and `--report FILE`
writes the results as JSON. One part alone is `pytest --part 2/4`.

No test needs a network, a key, or an account. Markets, clocks, and price sources are scripted, so results repeat.

## What the folders check

| Folder | What it covers |
|---|---|
| `tests/agents` | Every agent: its own behaviour, the contract each must keep, and what it says without data. |
| `tests/quant` | Indicators, statistics, volatility, portfolio, and model code against known answers and reference libraries. |
| `tests/strategy` | Back-test rules, costs, validation, and look-ahead checks. |
| `tests/data` | Price cleaning and quality, providers against recorded responses, calendars, storage, databases. |
| `tests/execution` | Fills, charges, the paper account, the ledger, and the broker boundary. |
| `tests/risk` | Every risk limit, both ways, and attempts to get round the layer. |
| `tests/security` | Settings, cryptography, guards, secrets in logs, the upload path, and permissions. |
| `tests/api` | Every route over HTTP, permissions, and errors. |
| `tests/ai` | Model adapters against documented shapes, the budget, and the answer checker. |
| `tests/integration` | Alerts and the background jobs. |
| `tests/release` | The whole journey, the web page's calls, the scanner, the example script, and the generated documents. |
| `tests/browser` | The workstation in Chromium: sign-in, trading screen, agents, assistant, news, screenshots. |

[`tests/MIGRATION.md`](../tests/MIGRATION.md) shows where each test of the earlier release went.

## Other checks

`ruff format --check`, `ruff check`, `mypy`, `bandit`, `pip-audit`, `python scripts/security_scan.py`, migrations up and
down, `python scripts/live_smoke_test.py`, `python scripts/stress_test.py`, and `python scripts/benchmark.py`. The
GitHub workflow runs the first group, the tests with PostgreSQL and the browser, the smoke test, and a container build
on every push to a `claude/**` or `feat/**` branch and on pull requests to `main`. A second job on Windows, with the
newest Python, starts `start.bat` twice, uses the installed application through the connection for the Claude app, and
runs the tests that need no PostgreSQL or browser.

## What is not tested

- Any live order with a broker, or the OANDA adapter against a real practice account.
- A call to a real AI model.
- The price services themselves. The automated tests use replies in each provider's format and need no network. The
  real services were tried by hand; [READINESS.md](READINESS.md) has the results.
- Weeks of continuous running, very large data volumes, or many users at once.
- Browsers other than Chromium, phones, and macOS.
- An external security review.

Test results from the last build are in [READINESS.md](READINESS.md).
