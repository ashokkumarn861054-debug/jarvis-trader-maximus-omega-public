# Project completion state

Written from [PROJECT_REQUIREMENTS_LEDGER.json](PROJECT_REQUIREMENTS_LEDGER.json) by
`python scripts/build_completion_state.py`. Change the ledger, not this page.

**Release classification:** Release candidate. Verified on Linux and Windows with stand-ins, and with real prices and news. Nothing was tested with a broker account or an AI model.

## Dashboard

| State | What it means | Requirements |
|---|---|---|
| NOT STARTED | Left out, with the reason | 3 |
| IN PROGRESS | Being built | 0 |
| IMPLEMENTED | Built, and it still needs something that is not in the repository, or a person's look | 7 |
| LOCALLY VERIFIED | Tests with labeled stand-ins pass (levels L0 and L1) | 118 |
| SANDBOX VERIFIED | It worked with a provider's practice account (L2) | 0 |
| LIVE READ-ONLY VERIFIED | It worked with the real service, reading only (L3) | 6 |
| LIVE EXECUTION VERIFIED | A real order went through it (L4) | 0 |
| **All** | | 134 |

- **Critical unresolved defects:** None known.
- **Current priority:** Review of pull request 1.
- **Last successful verification:** See docs/VERIFICATION_REPORT.md, which is made from the results.
- **Next task:** Take the first entry below that waits for something outside the repository, and give it what it needs.

## Waiting on something outside the repository

- **AI-08** Live calls to a language model. Needs: An API key for Anthropic, OpenAI, Gemini, or Perplexity, or a local Ollama model.
- **MKT-04** Send an order to a real practice account and compare the account afterwards. Needs: A practice account of yours at OANDA or Alpaca, and its key.
- **PLT-05** Run it on a hosted server so no laptop has to stay on. Needs: Your approval to deploy and a hosting account; the Render setup described costs money.
- **V5-15** News and dates of single Indian companies through your own Upstox account. Needs: A real Upstox account that is signed in on the Brokers page.
- **V5-26** A real order with real money. Needs: Your own decision, your broker account, and the steps in docs/LIVE_EXECUTION_POLICY.md.
- **V5-53** Speech recognition with a person’s voice, and the hologram on a person’s own desktop. Needs: A person with a Windows computer and a microphone.

## Left out for now

- **STR-06** Back-test option strategies on history. Reason: No free source of option price history is connected.
- **SEC-08** A sandbox for running generated code. Reason: The application never runs code from a person or a model, so there is nothing to sandbox.
- **SEC-09** Email verification, a second factor for the sign-in itself, and password reset by email. Reason: Needs a mail service; the owner can reset passwords from the command line meanwhile.

## Built, and still needs a person's look

- **PLT-07** Try Windows, macOS, Android, and iOS devices. Remaining: Use it on a home Windows PC and on macOS, and open the page on a real phone and tablet.
- **QA-02** An independent review pass over finished features, with failures repaired and covered by tests. Remaining: A second pass was made and its faults fixed, but by the same engineer. Have another person review the pull request.

## Discovery, audit, and control

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| AUD-01 | P1 | Record the starting repository, tools, tests, and CI. | LOCALLY VERIFIED |  |
| AUD-02 | P0 | Audit the earlier code and fix what was wrong, most serious first. | LOCALLY VERIFIED |  |
| AUD-03 | P2 | Show which parts depend on which. | LOCALLY VERIFIED |  |
| CTL-01 | P1 | Keep the five control files. | LOCALLY VERIFIED |  |
| CTL-02 | P1 | Every requirement has the ledger fields and one of the seven states; none is verified without evidence. | LOCALLY VERIFIED |  |
| CTL-03 | P2 | The dashboard is computed from the ledger. | LOCALLY VERIFIED |  |

## Architecture

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| ARC-01 | P1 | A modular application with separate layers for each domain. | LOCALLY VERIFIED |  |
| ARC-02 | P2 | Strong typing and static checks. | LOCALLY VERIFIED |  |
| ARC-03 | P1 | Structured logs and one place that turns errors into answers. | LOCALLY VERIFIED |  |
| ARC-04 | P1 | Explicit time zones and trading calendars. | LOCALLY VERIFIED |  |
| ARC-05 | P0 | Configuration drives behavior and a bad one stops the start. | LOCALLY VERIFIED |  |
| ARC-06 | P0 | Reliable storage with migrations and idempotent orders. | LOCALLY VERIFIED |  |
| ARC-07 | P1 | Bounded resources and graceful failure. | LOCALLY VERIFIED |  |

## AI orchestration

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| AI-01 | P1 | Classify the task, plan which agents to run, and choose tools. | LOCALLY VERIFIED |  |
| AI-02 | P1 | One interface for local and cloud models with structured answers. | LOCALLY VERIFIED |  |
| AI-03 | P2 | Choose the model by task, ability, size, and cost. | LOCALLY VERIFIED |  |
| AI-04 | P1 | Fall back and recover when a provider fails. | LOCALLY VERIFIED |  |
| AI-05 | P1 | Count tokens, cost, and time, and keep to a daily budget. | LOCALLY VERIFIED |  |
| AI-06 | P0 | Numbers come from calculations; model text is checked before it is shown. | LOCALLY VERIFIED |  |
| AI-07 | P0 | A supervisor coordinates agents, shows disagreement and doubt, and can only preview a trade. | LOCALLY VERIFIED |  |
| AI-08 | P2 | Live calls to a language model. | IMPLEMENTED | Set a key or run Ollama, then ask the AI council. |

## Specialist agents

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| AGT-01 | P1 | At least 100 distinct agents in ten divisions, each with inputs, outputs, and needs. | LOCALLY VERIFIED |  |
| AGT-02 | P1 | Each agent has a test of its own behavior. | LOCALLY VERIFIED |  |
| AGT-03 | P1 | Errors, time limits, and permissions are handled for every agent. | LOCALLY VERIFIED |  |
| AGT-04 | P1 | A machine-readable registry with status and test evidence, and documented limits. | LOCALLY VERIFIED |  |
| AGT-05 | P2 | Runs are recorded and visible to their owner only. | LOCALLY VERIFIED |  |
| AGT-A | P2 | Division A: market intelligence agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-B | P2 | Division B: technical analysis agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-C | P2 | Division C: quantitative research agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-D | P2 | Division D: order flow and microstructure agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-E | P2 | Division E: machine learning agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-F | P2 | Division F: strategy research agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-G | P2 | Division G: risk and portfolio agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-H | P2 | Division H: execution agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-I | P2 | Division I: operations agents cover the listed capabilities. | LOCALLY VERIFIED |  |
| AGT-J | P2 | Division J: governance and verification agents cover the listed capabilities. | LOCALLY VERIFIED |  |

## Market intelligence

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| INT-01 | P2 | Analysis across timeframes from seconds to months, with no invented tick data. | LOCALLY VERIFIED |  |
| INT-02 | P2 | VWAP, volume and market profile, order-flow imbalance, delta, and market structure. | LOCALLY VERIFIED |  |
| INT-03 | P2 | GARCH, hidden Markov, Bayesian, Kalman, cointegration, extreme values, Monte Carlo, and ensembles. | LOCALLY VERIFIED |  |
| INT-04 | P2 | Name market conditions, and pick strategies only where their own unseen trades worked. | LOCALLY VERIFIED |  |
| INT-05 | P0 | Forecasts carry ranges, are compared with simple baselines on unseen bars, and are scored later. | LOCALLY VERIFIED |  |
| INT-06 | P2 | Watch for drift in features and performance. | LOCALLY VERIFIED |  |

## Markets and data

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| DAT-01 | P0 | Prices come only from named sources or files, are checked, and say where they came from. | LOCALLY VERIFIED |  |
| DAT-02 | P1 | History import, normalisation, validation, duplicates, stale data, quality score, and storage. | LOCALLY VERIFIED |  |
| DAT-03 | P2 | A live price stream to the page. | LOCALLY VERIFIED |  |
| DAT-04 | P1 | Real calls to Upstox, Twelve Data, and Alpha Vantage. | LIVE READ-ONLY VERIFIED | Twelve Data and Alpha Vantage were called with their public demo keys only. |
| DAT-05 | P2 | Real calls to Binance, Kraken, Coinbase, and the European Central Bank's rates, including the exchange stream and order books. | LIVE READ-ONLY VERIFIED |  |
| MKT-01 | P2 | All thirteen market categories with their instruments, sources, limits, and a clear support state. | LOCALLY VERIFIED |  |
| MKT-02 | P0 | Data, account, and order connections are separate, and nothing is called connected without proof. | LOCALLY VERIFIED |  |
| MKT-03 | P1 | A practice-account adapter for OANDA that reaches the practice system and no other address. | LOCALLY VERIFIED |  |
| MKT-04 | P2 | Send an order to a real practice account and compare the account afterwards. | IMPLEMENTED | Connect the practice account on the Brokers page and send the smallest order. |
| MKT-05 | P0 | Jurisdiction rules for a person in India, with unavailable markets marked. | LOCALLY VERIFIED | The rules come from public pages and are not legal advice. |

## Strategy lab

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| STR-01 | P1 | Strategy templates and custom rules, event-driven back-tests with fees, slippage, impact, and volume limits. | LOCALLY VERIFIED | The vectorised evaluator only cross-checks the event-driven one; no page uses it. |
| STR-02 | P2 | Portfolio and pair back-tests. | LOCALLY VERIFIED |  |
| STR-03 | P1 | Walk-forward, unseen-data, sensitivity, random-timing, and overfitting checks. | LOCALLY VERIFIED |  |
| STR-04 | P1 | Every back-test states its data, costs, execution rules, bias controls, and limits, with the listed measures. | LOCALLY VERIFIED |  |
| STR-05 | P2 | Versioned strategies and experiments that can be repeated. | LOCALLY VERIFIED |  |
| STR-06 | P3 | Back-test option strategies on history. | NOT STARTED | Needs a licensed source of option history. |
| STR-07 | P3 | Back-test a listed futures contract on its own history. | LIVE READ-ONLY VERIFIED | A contract has only its own two to three months of history. Earlier contracts are not joined to it. |

## Risk and execution safety

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| RSK-01 | P0 | An independent risk authority enforces every listed limit on each new position. | LOCALLY VERIFIED |  |
| RSK-02 | P0 | No agent, strategy, or edited request can get past the risk layer. | LOCALLY VERIFIED |  |
| RSK-03 | P0 | No duplicate execution, even with parallel requests. | LOCALLY VERIFIED |  |
| RSK-04 | P0 | Stale or invalid prices are refused and do not set off stops. | LOCALLY VERIFIED |  |
| RSK-05 | P0 | An emergency stop. | LOCALLY VERIFIED |  |
| RSK-06 | P0 | A tamper-evident audit log. | LOCALLY VERIFIED |  |
| RSK-07 | P0 | Real-money trading is off until the operator allows it and the owner gives a permission with narrow bounds. | LOCALLY VERIFIED |  |
| RSK-08 | P1 | Portfolio risk figures: value at risk, shortfall, stress, drawdown, correlation, and time to exit. | LOCALLY VERIFIED |  |
| RSK-09 | P0 | Paper accounting that books every rupee, with real charges. | LOCALLY VERIFIED |  |

## Platform and deployment

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| PLT-01 | P1 | A central service with sign-in, stored data, background jobs, and health checks. | LOCALLY VERIFIED |  |
| PLT-02 | P1 | A container image, and a Compose setup with PostgreSQL. | LOCALLY VERIFIED |  |
| PLT-03 | P1 | Backup and restore. | LOCALLY VERIFIED |  |
| PLT-04 | P2 | Document hosting needs, resources, scaling, cost, secrets, recovery, and health checks. | LOCALLY VERIFIED |  |
| PLT-05 | P2 | Run it on a hosted server so no laptop has to stay on. | IMPLEMENTED | Deploy, then check /api/v1/health and /api/v1/ready on it. |
| PLT-06 | P2 | A page that works on phones and can be installed. | LOCALLY VERIFIED |  |
| PLT-07 | P3 | Try Windows, macOS, Android, and iOS devices. | IMPLEMENTED | Use it on a home Windows PC and on macOS, and open the page on a real phone and tablet. |

## User interface

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| UX-01 | P1 | One workstation for markets, instruments, charts, analysis, trading, risk, lab, agents, assistant, news, pictures, alerts, history, and settings. | LOCALLY VERIFIED |  |
| UX-02 | P2 | Facts, calculations, model text, forecasts, warnings, and account states are told apart. | LOCALLY VERIFIED |  |
| UX-03 | P2 | Keyboard use and a table view of charts. | LOCALLY VERIFIED | Not checked with a screen reader. |

## Security

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| SEC-01 | P0 | Sign-in with strong password hashing, lockout, and session revocation. | LOCALLY VERIFIED |  |
| SEC-02 | P0 | Roles and key scopes checked on every route, and data kept per person. | LOCALLY VERIFIED |  |
| SEC-03 | P0 | Input is validated and bad input never crashes a route. | LOCALLY VERIFIED |  |
| SEC-04 | P0 | Secrets are never logged, shown, or committed. | LOCALLY VERIFIED |  |
| SEC-05 | P1 | Stored pictures encrypted; secure cookies and strict browser headers; protection from forged requests. | LOCALLY VERIFIED |  |
| SEC-06 | P1 | Dependency and static security checks. | LOCALLY VERIFIED |  |
| SEC-07 | P0 | No text from anyone is run as code; agents have no tools beyond reading and previewing. | LOCALLY VERIFIED |  |
| SEC-08 | P3 | A sandbox for running generated code. | NOT STARTED | Add only if the application ever runs code. |
| SEC-09 | P2 | Email verification, a second factor for the sign-in itself, and password reset by email. | NOT STARTED | Choose a mail service, then add them. An authenticator app already protects real orders. |

## Quality and performance

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| QA-01 | P1 | Unit, integration, API, data, agent, AI, quantitative, risk, security, and release tests all pass. | LOCALLY VERIFIED |  |
| QA-02 | P1 | An independent review pass over finished features, with failures repaired and covered by tests. | IMPLEMENTED | A second pass was made and its faults fixed, but by the same engineer. Have another person review the pull request. |
| QA-03 | P1 | Automatic checks on every push. | LOCALLY VERIFIED |  |
| PERF-01 | P2 | Measure speed, load, and memory, and state the machine. | LOCALLY VERIFIED |  |

## Documentation and delivery

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| DOC-01 | P2 | Documentation for every listed topic, matching the code. | LOCALLY VERIFIED |  |
| DOC-02 | P2 | Examples that run. | LOCALLY VERIFIED |  |
| DOC-03 | P3 | Old or contradictory reports removed, keeping history. | LOCALLY VERIFIED |  |
| DOC-04 | P2 | An evidence-based readiness assessment without a valuation. | LOCALLY VERIFIED |  |
| DEL-01 | P1 | Record how to resume: branch, checks run, open failures, blockers, next task, and commands. | LOCALLY VERIFIED |  |
| DEL-02 | P0 | Nothing live, paid, published, deployed, or rewritten without approval. | LOCALLY VERIFIED |  |
| DEL-03 | P1 | Every outside blocker is named with what it needs. | LOCALLY VERIFIED |  |
| DEL-04 | P1 | A final report in the form the brief asks for, without inflated figures. | LOCALLY VERIFIED |  |

## Version 5: name and workstation

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-01 | P1 | The new name everywhere, while accounts, settings, and folders from before keep working. | LOCALLY VERIFIED |  |
| V5-02 | P1 | A workstation at a professional level: mission control, up to four linked charts with an engine of its own, risk center, dark and light, phone width. | LOCALLY VERIFIED |  |

## Version 5: prices and news

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-10 | P1 | Every listed Indian share, fund, index, and future, read once a day. | LIVE READ-ONLY VERIFIED |  |
| V5-11 | P0 | Prices that jump or contradict themselves are set aside and never used for an order. | LOCALLY VERIFIED |  |
| V5-12 | P0 | Each price has one word for its state (live, delayed, historical, cached, unconfirmed, simulated, estimated, or unavailable), and its way from the source can be opened. | LOCALLY VERIFIED |  |
| V5-13 | P2 | Live prices over one connection for each instrument; late ones are dropped and gaps reported. | LIVE READ-ONLY VERIFIED |  |
| V5-14 | P1 | News of official publishers with source, time, and what is confirmed; contradictions are shown; the official calendar of 2027. | LIVE READ-ONLY VERIFIED |  |
| V5-15 | P2 | News and dates of single Indian companies through your own Upstox account. | LOCALLY VERIFIED | Try it with a real sign-in. |
| V5-16 | P1 | Read a picture of a chart: candles, scale, averages, instrument, and bar size; structure and zones as hypotheses; all of it compared with real prices. | LOCALLY VERIFIED | Try pictures from other charting programs. |

## Version 5: broker accounts and real orders

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-20 | P0 | Upstox, Zerodha, Alpaca, and OANDA behind one interface, each saying only what it can do. | LOCALLY VERIFIED |  |
| V5-21 | P0 | Real orders are off until the operator allows them and the owner gives a permission with an end, an amount, and a number of orders. | LOCALLY VERIFIED |  |
| V5-22 | P0 | Fifty checks before an order, and again when it is confirmed; what was shown is exactly what is sent. | LOCALLY VERIFIED |  |
| V5-23 | P0 | Every state of an order is stored; an order without a clear answer is never sent again. | LOCALLY VERIFIED |  |
| V5-24 | P0 | The account is compared with the broker again and again; a difference blocks new orders until the owner accepts it. | LOCALLY VERIFIED |  |
| V5-25 | P0 | Emergency stops for an account, a strategy, a person, and the whole server. | LOCALLY VERIFIED |  |
| V5-26 | P2 | A real order with real money. | IMPLEMENTED | Never done, and never to be done by a program or a test. |
| V5-27 | P0 | A route is closed for real money unless a rule clearly allows it for the person’s country. | LOCALLY VERIFIED |  |

## Version 5: AI council and agents

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-30 | P1 | JARVIS, ULTRON, OPTIMUS PRIME, and BUMBLEBEE, each through its real provider; Perplexity with sources from the web. | LOCALLY VERIFIED | Ask them with real keys (AI-08). |
| V5-31 | P1 | Members are asked separately; each claim is measured against the evidence, and disagreement is shown, not averaged. | LOCALLY VERIFIED |  |
| V5-32 | P1 | Each agent declares its version, permissions, budget, and what it is not for; quick and heavy work wait in separate queues. | LOCALLY VERIFIED |  |

## Version 5: strategy lab

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-40 | P1 | Overnight interest, borrowing, and an own rate in back-tests; settings are searched, confirmed, and judged on three separate parts. | LOCALLY VERIFIED |  |
| V5-41 | P1 | A saved strategy needs a paper trial on new prices before a real order may name it. | LOCALLY VERIFIED |  |

## Version 5: voice and desktop companion

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-50 | P1 | Voice on every page: it asks and prepares, and never confirms. | LOCALLY VERIFIED |  |
| V5-51 | P1 | A small hologram on the Windows desktop with its own drawings, states, alerts, and answers. | LOCALLY VERIFIED |  |
| V5-52 | P0 | The companion has a key of its own that can read and ask and nothing else. | LOCALLY VERIFIED |  |
| V5-53 | P2 | Speech recognition with a person’s voice, and the hologram on a person’s own desktop. | IMPLEMENTED | Speak to it, and use it for a day. |

## Version 5: security

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-60 | P1 | A threat model for fourteen kinds of attack, and a map of what crosses each border. | LOCALLY VERIFIED |  |
| V5-61 | P0 | An authenticator app for real orders and looser limits; broker keys encrypted and tied to their account. | LOCALLY VERIFIED |  |
| V5-62 | P0 | A website cannot pass itself off as this server, and the first account is made only at the computer itself. | LOCALLY VERIFIED |  |
| V5-63 | P1 | Packages are installed by checksum. | LOCALLY VERIFIED |  |

## Version 5: operations and proof

| ID | Priority | Requirement | State | What is left |
|---|---|---|---|---|
| V5-70 | P1 | One reference follows a question, a job, or an order through every step. | LOCALLY VERIFIED |  |
| V5-71 | P1 | A list of what needs attention, each with what to do, and a runbook with a chapter for each. | LOCALLY VERIFIED |  |
| V5-72 | P1 | Daily backups, a backup before every upgrade, and a restore by double-click. | LOCALLY VERIFIED |  |
| V5-73 | P1 | It runs on a modest computer: two cores, no graphics card, little memory. | LOCALLY VERIFIED |  |
| V5-74 | P1 | One command checks everything; each test has a level; the report is made from the results. | LOCALLY VERIFIED |  |

## Picking the work up again

- Branch: `claude/project-thread-dtl88x`, started from `58c9559`. The latest commit is at the top of `git log`.
- Unresolved test failures: none known.
- Read this page and the ledger first, check `git status`, then take the first entry you can act on.

```bash
pip install -r requirements-dev.txt
python scripts/verify.py --report docs/evidence/verify.json
python scripts/check_sources.py --json docs/evidence/sources.json
python scripts/build_verification_report.py
python scripts/build_completion_state.py
```
