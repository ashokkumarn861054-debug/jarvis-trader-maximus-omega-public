# Baseline audit

The state of the project before version 5.0.0 was started: commit `c6a3a6d` on branch `claude/project-thread-dtl88x`,
inspected on 29 December 2026. Everything below was read in the code or measured on that commit, not taken from the
earlier reports. What has changed since is in the [change log](../../CHANGELOG.md).

## Repository

| Fact | Value |
|---|---|
| Remote, default branch | GitHub, `main` at `58c9559`; pull request 1 (this branch) open, not merged |
| Object format | SHA-256, so `actions/checkout` cannot clone it and CI fetches by hand |
| Uncommitted work | None |
| Commits on the branch | 100 |
| Runtime | Python 3.11 to 3.15; no Node.js needed to run it, only for the browser test |
| Platforms tested | Linux (Python 3.11) and Windows Server 2025 (Python 3.15) at GitHub |

## What runs

One FastAPI process serves the API and the web page, uses SQLite or PostgreSQL, and runs the background jobs in itself
or as a second process. [ARCHITECTURE.md](../ARCHITECTURE.md) has the map; it matched the code.

| Area | Lines | Main evidence |
|---|---|---|
| Web server, 120 operations on 114 paths | 2,706 | `apps/api/routers/`, `apps/api/container.py` |
| Web page | 2,661 | `apps/web/js/` |
| Market data and instruments | 5,428 | `services/market_data/`, `services/markets/` |
| Quantitative methods, back-tests | 8,078 | `services/quantitative/`, `services/research/` |
| 130 agents and the supervisor | 8,351 | `services/agents/` |
| Paper execution and risk | 3,980 | `services/execution/`, `services/risk/` |
| Model gateway, news, pictures, alerts, accounts | 2,939 | `services/ai_gateway/`, `news/`, `ocr/`, `vision/`, `monitoring/`, `accounts/` |
| Database: 24 tables, 2 migrations | 1,605 | `infrastructure/database/`, `infrastructure/migrations/` |
| Connection for the Claude app, 12 tools | 411 | `apps/mcp/` |
| Tests | 14,692 | `tests/` |

## Test and CI baseline

| Check | Result |
|---|---|
| `pytest` with PostgreSQL and a browser | 1,817 passed, 0 failed, 0 skipped; 95.7% of statements |
| `ruff`, `mypy`, `bandit`, `scripts/security_scan.py`, `pip-audit` | No finding; one Pillow advisory accepted with a test that guards it |
| Migrations up, down, up | Pass on SQLite and PostgreSQL |
| GitHub: `verify` (Linux, container build), `windows` | Both green on `c6a3a6d` |

By the evidence levels of the 5.0.0 directive this was **L1** (mocks) for everything, and **L3** (live, read-only) for
prices from Upstox, Binance, Kraken, Coinbase, and the European Central Bank, which were used by hand. Nothing had
reached **L2** (a broker's practice account) or **L4** (a real order).

## Feature truth

| Feature | Truth at the baseline |
|---|---|
| Paper trading with 36 risk checks and a signed approval | Works; `services/risk/authority.py`, `services/execution/paper/` |
| Live trading | Absent by design: the setting can only be false, and a true value stops the start |
| Broker connection | One OANDA practice adapter that no route uses; never tried on a real account |
| Order lifecycle for a broker | Absent: no stored intent, no states, no reconciliation, no kill switch beyond the paper account |
| AI providers | Anthropic, OpenAI, Gemini, Ollama; tested on documented reply shapes only, no key; no Perplexity |
| AI council | A supervisor weighs agents; there are no named identities and no exchange between providers |
| Agents | 130 distinct agents, all deterministic or statistical; no declared version, budget, or non-goals |
| News | Entered by hand; no feed, no economic calendar |
| Voice, Windows companion | Absent |
| Web page | Works on computers and phones; plain, with fixed charts and no drawings |

No duplicate implementations, stubs, or `TODO` markers were found in the code.

## Risks found

| Risk | Where | Weight |
|---|---|---|
| Nothing would reconcile a broker's state after a lost answer | No code existed | High before any live order |
| The emergency stop covers one paper account, not the whole system | `services/execution/paper/engine.py` | High before any live order |
| Limits have no history: who changed what, and when, is only in the audit log | `risk_settings` table | Medium |
| No second step to confirm a sensitive change; a stolen session is enough | `services/accounts/` | High before any live order |
| Sign-in limits are counted for each process | `services/accounts/` | Low on one computer |
| Broker and model secrets come only from the environment; nothing is stored encrypted for a person | `core/configuration/settings.py` | Medium |
| One person's review of all of this is still missing | Pull request 1 | High before relying on it |

## Data provenance gaps

- Every bar and quote carries its source, class, event time, and retrieval time. Missing: the kind of price (last, bid,
  close) as its own field, the chain of steps a value went through, and a place where rejected data is kept.
- Bad bars are dropped and counted, not quarantined for a look later.
- The instrument list has 103 entries without a market identifier code (MIC), and no expiry for futures and options.

## Resource bottlenecks

Measured on four cores ([READINESS.md](../READINESS.md)): under load the server answers 73 requests a second with a
median of 57 ms, and its memory peaks at 378 MB.
The slow parts are back-tests with walk-forward (seconds) and the machine-learning agents, which load their libraries on
first use. No GPU is used anywhere.

## Backlog, in the order of the work

1. New name with the old data kept; new workstation design (sections 15, 25).
2. One execution gateway: stored intents, states, modes, authorization, collars, emergency stops, reconciliation
   (sections 6, 7).
3. Broker plug-ins with contract tests, a capability matrix, and rules by country (sections 5, 17).
4. Named AI identities, a Perplexity adapter, and the council workflow (section 10).
5. Voice, then the Windows companion as its own process (sections 13, 14).
6. Agent declarations, lab additions, provenance and quarantine, news feeds and calendars (sections 4, 8, 11, 12).
7. Threat model, live policy, runbook, verification report (sections 16, 19, 20, 22).

## Assumptions and unknowns

- One owner, in India, on a Windows computer without a graphics card. The person asked not to be asked questions.
- No broker, AI, or hosting account is known, so adapters can only be tested on fixtures in each service's documented
  format until the owner connects one.
- Whether an Indian resident may use a given foreign route depends on RBI, FEMA, and SEBI rules that change. Unclear
  routes stay blocked.
