# Project completion state

Written from [PROJECT_REQUIREMENTS_LEDGER.json](PROJECT_REQUIREMENTS_LEDGER.json) by
`python scripts/build_completion_state.py`. Change the ledger, not this page.

**Release classification:** B. Locally complete, external activation required

## Dashboard

| Measure | Count |
|---|---|
| Total requirements | 98 |
| Verified | 90 |
| In progress | 0 |
| Implemented but unverified | 2 |
| Not started | 0 |
| Blocked by something outside the repository | 3 |
| Deferred, with a reason | 3 |

- **Critical unresolved defects:** None known.
- **Current priority:** Review of the pull request.
- **Last successful verification:** 29 December 2026: 1,817 tests pass with PostgreSQL and a browser, and lint, type, and security checks have no findings. GitHub repeats them, with the container build, on every push, and installs and tests the application on Windows; pull request 1 shows its results for the newest commit.
- **Next task:** Turn on the sources you want and run the connection tests (see the blocked entries).

## Waiting on something outside the repository

- **AI-08** Live calls to a language model. Needs: An API key for Anthropic, OpenAI, or Gemini, or a local Ollama model.
- **MKT-04** Use the practice adapter with a real practice account. Needs: An OANDA practice account and token, and your approval to send orders to it.
- **PLT-05** Run it on a hosted server so no laptop has to stay on. Needs: Your approval to deploy and a hosting account; the Render setup described costs money.

## Deferred

- **STR-06** Back-test option and futures strategies on history. Reason: No free source of option or futures price history is connected.
- **SEC-08** A sandbox for running generated code. Reason: The application never runs code from a person or a model, so there is nothing to sandbox.
- **SEC-09** Email verification, two-factor sign-in, and password reset by email. Reason: Needs a mail service; the owner can reset passwords from the command line meanwhile.

## Not yet verified

- **PLT-07** Try Windows, macOS, Android, and iOS devices. Remaining: Use it on a home Windows PC and on macOS, and open the page on a real phone and tablet.
- **QA-02** An independent review pass over finished features, with failures repaired and covered by tests. Remaining: A second pass was made and its faults fixed, but by the same engineer. Have another person review the pull request.

## Discovery, audit, and control

| ID | Priority | Requirement | Status |
|---|---|---|---|
| AUD-01 | P1 | Record the starting repository, tools, tests, and CI. | VERIFIED |
| AUD-02 | P0 | Audit the earlier code and fix what was wrong, most serious first. | VERIFIED |
| AUD-03 | P2 | Show which parts depend on which. | VERIFIED |
| CTL-01 | P1 | Keep the five control files. | VERIFIED |
| CTL-02 | P1 | Every requirement has the ten ledger fields and an allowed status; none is verified without evidence. | VERIFIED |
| CTL-03 | P2 | The dashboard is computed from the ledger. | VERIFIED |

## Architecture

| ID | Priority | Requirement | Status |
|---|---|---|---|
| ARC-01 | P1 | A modular application with separate layers for each domain. | VERIFIED |
| ARC-02 | P2 | Strong typing and static checks. | VERIFIED |
| ARC-03 | P1 | Structured logs and one place that turns errors into answers. | VERIFIED |
| ARC-04 | P1 | Explicit time zones and trading calendars. | VERIFIED |
| ARC-05 | P0 | Configuration drives behaviour and a bad one stops the start. | VERIFIED |
| ARC-06 | P0 | Reliable storage with migrations and idempotent orders. | VERIFIED |
| ARC-07 | P1 | Bounded resources and graceful failure. | VERIFIED |

## AI orchestration

| ID | Priority | Requirement | Status |
|---|---|---|---|
| AI-01 | P1 | Classify the task, plan which agents to run, and choose tools. | VERIFIED |
| AI-02 | P1 | One interface for local and cloud models with structured answers. | VERIFIED |
| AI-03 | P2 | Choose the model by task, ability, size, and cost. | VERIFIED |
| AI-04 | P1 | Fall back and recover when a provider fails. | VERIFIED |
| AI-05 | P1 | Count tokens, cost, and time, and keep to a daily budget. | VERIFIED |
| AI-06 | P0 | Numbers come from calculations; model text is checked before it is shown. | VERIFIED |
| AI-07 | P0 | A supervisor coordinates agents, shows disagreement and doubt, and can only preview a trade. | VERIFIED |
| AI-08 | P2 | Live calls to a language model. | BLOCKED_EXTERNAL |

## Specialist agents

| ID | Priority | Requirement | Status |
|---|---|---|---|
| AGT-01 | P1 | At least 100 distinct agents in ten divisions, each with inputs, outputs, and needs. | VERIFIED |
| AGT-02 | P1 | Each agent has a test of its own behaviour. | VERIFIED |
| AGT-03 | P1 | Errors, time limits, and permissions are handled for every agent. | VERIFIED |
| AGT-04 | P1 | A machine-readable registry with status and test evidence, and documented limits. | VERIFIED |
| AGT-05 | P2 | Runs are recorded and visible to their owner only. | VERIFIED |
| AGT-A | P2 | Division A: market intelligence agents cover the listed capabilities. | VERIFIED |
| AGT-B | P2 | Division B: technical analysis agents cover the listed capabilities. | VERIFIED |
| AGT-C | P2 | Division C: quantitative research agents cover the listed capabilities. | VERIFIED |
| AGT-D | P2 | Division D: order flow and microstructure agents cover the listed capabilities. | VERIFIED |
| AGT-E | P2 | Division E: machine learning agents cover the listed capabilities. | VERIFIED |
| AGT-F | P2 | Division F: strategy research agents cover the listed capabilities. | VERIFIED |
| AGT-G | P2 | Division G: risk and portfolio agents cover the listed capabilities. | VERIFIED |
| AGT-H | P2 | Division H: execution agents cover the listed capabilities. | VERIFIED |
| AGT-I | P2 | Division I: operations agents cover the listed capabilities. | VERIFIED |
| AGT-J | P2 | Division J: governance and verification agents cover the listed capabilities. | VERIFIED |

## Market intelligence

| ID | Priority | Requirement | Status |
|---|---|---|---|
| INT-01 | P2 | Analysis across timeframes from seconds to months, with no invented tick data. | VERIFIED |
| INT-02 | P2 | VWAP, volume and market profile, order-flow imbalance, delta, and market structure. | VERIFIED |
| INT-03 | P2 | GARCH, hidden Markov, Bayesian, Kalman, cointegration, extreme values, Monte Carlo, and ensembles. | VERIFIED |
| INT-04 | P2 | Name market conditions, and pick strategies only where their own unseen trades worked. | VERIFIED |
| INT-05 | P0 | Forecasts carry ranges, are compared with simple baselines on unseen bars, and are scored later. | VERIFIED |
| INT-06 | P2 | Watch for drift in features and performance. | VERIFIED |

## Markets and data

| ID | Priority | Requirement | Status |
|---|---|---|---|
| DAT-01 | P0 | Prices come only from named sources or files, are checked, and say where they came from. | VERIFIED |
| DAT-02 | P1 | History import, normalisation, validation, duplicates, stale data, quality score, and storage. | VERIFIED |
| DAT-03 | P2 | A live price stream to the page. | VERIFIED |
| DAT-04 | P1 | Real calls to Upstox, Twelve Data, and Alpha Vantage. | VERIFIED |
| DAT-05 | P2 | Real calls to Binance, Kraken, Coinbase, and the European Central Bank's rates, including the exchange stream and order books. | VERIFIED |
| MKT-01 | P2 | All thirteen market categories with their instruments, sources, limits, and a clear support state. | VERIFIED |
| MKT-02 | P0 | Data, account, and order connections are separate, and nothing is called connected without proof. | VERIFIED |
| MKT-03 | P1 | An OANDA practice-account adapter that reaches the practice system and no other address. | VERIFIED |
| MKT-04 | P2 | Use the practice adapter with a real practice account. | BLOCKED_EXTERNAL |
| MKT-05 | P0 | Jurisdiction rules for a person in India, with unavailable markets marked. | VERIFIED |

## Strategy lab

| ID | Priority | Requirement | Status |
|---|---|---|---|
| STR-01 | P1 | Strategy templates and custom rules, event-driven back-tests with fees, slippage, impact, and volume limits. | VERIFIED |
| STR-02 | P2 | Portfolio and pair back-tests. | VERIFIED |
| STR-03 | P1 | Walk-forward, unseen-data, sensitivity, random-timing, and overfitting checks. | VERIFIED |
| STR-04 | P1 | Every back-test states its data, costs, execution rules, bias controls, and limits, with the listed measures. | VERIFIED |
| STR-05 | P2 | Versioned strategies and experiments that can be repeated. | VERIFIED |
| STR-06 | P3 | Back-test option and futures strategies on history. | DEFERRED_WITH_REASON |

## Risk and execution safety

| ID | Priority | Requirement | Status |
|---|---|---|---|
| RSK-01 | P0 | An independent risk authority enforces every listed limit on each new position. | VERIFIED |
| RSK-02 | P0 | No agent, strategy, or edited request can get past the risk layer. | VERIFIED |
| RSK-03 | P0 | No duplicate execution, even with parallel requests. | VERIFIED |
| RSK-04 | P0 | Stale or invalid prices are refused and do not set off stops. | VERIFIED |
| RSK-05 | P0 | An emergency stop. | VERIFIED |
| RSK-06 | P0 | A tamper-evident audit log. | VERIFIED |
| RSK-07 | P0 | Real-money trading is off until the operator allows it and the owner gives a permission with narrow bounds. | VERIFIED |
| RSK-08 | P1 | Portfolio risk figures: value at risk, shortfall, stress, drawdown, correlation, and time to exit. | VERIFIED |
| RSK-09 | P0 | Paper accounting that books every rupee, with real charges. | VERIFIED |

## Platform and deployment

| ID | Priority | Requirement | Status |
|---|---|---|---|
| PLT-01 | P1 | A central service with sign-in, stored data, background jobs, and health checks. | VERIFIED |
| PLT-02 | P1 | A container image, and a Compose setup with PostgreSQL. | VERIFIED |
| PLT-03 | P1 | Backup and restore. | VERIFIED |
| PLT-04 | P2 | Document hosting needs, resources, scaling, cost, secrets, recovery, and health checks. | VERIFIED |
| PLT-05 | P2 | Run it on a hosted server so no laptop has to stay on. | BLOCKED_EXTERNAL |
| PLT-06 | P2 | A page that works on phones and can be installed. | VERIFIED |
| PLT-07 | P3 | Try Windows, macOS, Android, and iOS devices. | IMPLEMENTED_UNVERIFIED |

## User interface

| ID | Priority | Requirement | Status |
|---|---|---|---|
| UX-01 | P1 | One workstation for markets, instruments, charts, analysis, trading, risk, lab, agents, assistant, news, pictures, alerts, history, and settings. | VERIFIED |
| UX-02 | P2 | Facts, calculations, model text, forecasts, warnings, and account states are told apart. | VERIFIED |
| UX-03 | P2 | Keyboard use and a table view of charts. | VERIFIED |

## Security

| ID | Priority | Requirement | Status |
|---|---|---|---|
| SEC-01 | P0 | Sign-in with strong password hashing, lockout, and session revocation. | VERIFIED |
| SEC-02 | P0 | Roles and key scopes checked on every route, and data kept per person. | VERIFIED |
| SEC-03 | P0 | Input is validated and bad input never crashes a route. | VERIFIED |
| SEC-04 | P0 | Secrets are never logged, shown, or committed. | VERIFIED |
| SEC-05 | P1 | Stored pictures encrypted; secure cookies and strict browser headers; protection from forged requests. | VERIFIED |
| SEC-06 | P1 | Dependency and static security checks. | VERIFIED |
| SEC-07 | P0 | No text from anyone is run as code; agents have no tools beyond reading and previewing. | VERIFIED |
| SEC-08 | P3 | A sandbox for running generated code. | DEFERRED_WITH_REASON |
| SEC-09 | P2 | Email verification, two-factor sign-in, and password reset by email. | DEFERRED_WITH_REASON |

## Quality and performance

| ID | Priority | Requirement | Status |
|---|---|---|---|
| QA-01 | P1 | Unit, integration, API, data, agent, AI, quantitative, risk, security, and release tests all pass. | VERIFIED |
| QA-02 | P1 | An independent review pass over finished features, with failures repaired and covered by tests. | IMPLEMENTED_UNVERIFIED |
| QA-03 | P1 | Automatic checks on every push. | VERIFIED |
| PERF-01 | P2 | Measure speed, load, and memory, and state the machine. | VERIFIED |

## Documentation and delivery

| ID | Priority | Requirement | Status |
|---|---|---|---|
| DOC-01 | P2 | Documentation for every listed topic, matching the code. | VERIFIED |
| DOC-02 | P2 | Examples that run. | VERIFIED |
| DOC-03 | P3 | Old or contradictory reports removed, keeping history. | VERIFIED |
| DOC-04 | P2 | An evidence-based readiness assessment without a valuation. | VERIFIED |
| DEL-01 | P1 | Record how to resume: branch, checks run, open failures, blockers, next task, and commands. | VERIFIED |
| DEL-02 | P0 | Nothing live, paid, published, deployed, or rewritten without approval. | VERIFIED |
| DEL-03 | P1 | Every outside blocker is named with what it needs. | VERIFIED |
| DEL-04 | P1 | A final report with the fourteen sections and an honest classification. | VERIFIED |

## Picking the work up again

- Branch: `claude/project-thread-dtl88x`, started from `58c9559`. The latest commit is at the top of `git log`.
- Unresolved test failures: none known.
- Read this page and the ledger first, check `git status`, then take the first blocked or unverified entry you can act on.

```bash
pip install -r requirements-dev.txt
ruff format --check . && ruff check .
mypy core services adapters infrastructure apps scripts
bandit -q -r apps core services adapters infrastructure scripts
PYTHONPATH=. python scripts/security_scan.py
pytest --cov=core --cov=services --cov=adapters --cov=infrastructure --cov=apps
PYTHONPATH=. python scripts/live_smoke_test.py
```
