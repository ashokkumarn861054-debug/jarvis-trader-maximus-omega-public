# Readiness

How far this build can be relied on, as of 29 December 2026. Measurements come from the build machine (4 CPUs,
Linux, Python 3.11). No valuation of the software is given.

## Short answer

| Use | Ready? |
|---|---|
| Research and paper trading on your own computer | Yes, with the gaps below |
| A server for you alone, behind HTTPS | Not tried on a real host |
| A server for other people | No. Free data plans are for personal use, and email addresses are not checked |
| Real orders | Built and switched off. Tested against a pretend broker only, never with a real account. See [LIVE_EXECUTION_POLICY.md](LIVE_EXECUTION_POLICY.md) |

## What works

- Prices from named sources or your own files, with source and age, and "no data" when there is none.
- Technical, statistical, volatility, portfolio, and risk calculations, run by 130 agents and an assistant.
- A strategy lab with charges, spread, unseen-data, and luck checks.
- A paper account with a ledger, stops, an independent risk layer, and an emergency stop.
- Sign-in, roles, API keys, a signed audit log, backup and restore.
- A web page that works at phone width and can be installed.

[PROJECT_COMPLETION_STATE.md](../PROJECT_COMPLETION_STATE.md) lists each requirement and its evidence.

## What was checked

| Check | Result |
|---|---|
| Tests, with PostgreSQL 16 and Chromium | 1,817 pass and none are skipped, on 29 December 2026 |
| Line coverage of the application code | 95.7% |
| Formatting, lint, and type checks | No findings |
| bandit and the repository's secret scan | No findings |
| pip-audit | No known vulnerability; one advisory is skipped and explained in [SECURITY.md](SECURITY.md) |
| Database migrations up, down, and up | Passed |
| A real server used over the network | Passed |
| Container image build | Passed |
| Windows Server 2025 with Python 3.15, on GitHub | `start.bat` installed and opened it twice, the connection for the Claude app answered, and the tests passed; those for PostgreSQL and the browser run only on Linux |
| A fresh install, asked about Reliance on real prices | Answered, and previewed a paper order |

## Outside services

| Service | Checked |
|---|---|
| Upstox | Real calls on 28 and 29 December 2026, the second day while the exchange was open |
| Twelve Data, Alpha Vantage | Real calls on 28 December 2026, with their public demo keys |
| Binance, Kraken, Coinbase | Real calls on 29 December 2026: every listed pair and bar length, quotes, order books, trades, and Binance's live stream |
| European Central Bank, through Frankfurter | Real calls on 29 December 2026: daily rates for 18 currency pairs |
| Anthropic, OpenAI, Gemini, Ollama | Not called; tested against stand-ins |
| Upstox, Zerodha, Alpaca, OANDA as brokers | Not used; tested against stand-ins only |

## Tried on real prices

On 29 December 2026, by hand, against the running application.

| What | Result |
|---|---|
| Price sources | 193 calls to Binance, Kraken, Coinbase, and the European Central Bank's rates, none failed. Daily closes on Kraken and Coinbase usually differ by less than 0.04%, and at most by 0.25% |
| Live stream | Three coins on Binance, 25 updates each in 25 seconds |
| Agents | All 130 on Reliance, Bitcoin, Dogecoin, and the euro. None failed; those without the data they need said so |
| Paper orders | Bitcoin, Dogecoin, Reliance, and TCS: bought, partly sold, stops moved, and closed. Charges, profit, exposure, and cash matched a calculation by hand |
| Orders that must be refused | Too large, more than held, short selling of Indian shares, a stop on the wrong side, and closing twice: all refused, with the reason |
| Risk figures | 95% value at risk of 2,130 rupees against 2,133 from a separate calculation; expected shortfall 3,406 against 3,377 |
| Alerts | Three fired when their condition was met, and the fourth, whose condition was not met, stayed quiet |
| Back-tests | Single, portfolio, pair, and comparison tests on up to 5,000 real bars |
| Connection for the Claude app | All 12 tools with the official MCP client. The file passes the official checker |

The same work found faults that made-up prices had hidden. The largest: several agents took luck for a pattern. On
prices made by pure chance, they claimed one this often:

| Agent | Before | Now |
|---|---|---|
| Statistical arbitrage | 95% | 0% |
| Hidden market states | 94% | 0% |
| Regime detection | 68% | 4% |
| Forecast calibration | 44% | 0% |
| Pairs strategy | 38% | 17% |
| Mean reversion | about 22% | 8% |

They still find a pattern when there is one. The others are listed in
[IMPLEMENTATION_CHANGELOG.md](../IMPLEMENTATION_CHANGELOG.md).

Price ranges were measured on the daily history of four Indian shares, the NIFTY 50, three coins, and two currency
pairs, for 1, 5, 21, and 63 days ahead. This is how often the range for 9 of 10 cases held, where 90% is right:

| Market | Moves replayed as they were (before) | Moves sized for today's swings (now) |
|---|---|---|
| All days | 89 to 90% | 89 to 91% |
| The most nervous fifth of days | 80 to 83% | 91 to 93% |
| The calmest fifth of days | 93 to 96% | 86 to 91% |

On hourly and 15-minute bars of seven markets, the new ranges were also closer to 90% in nervous times. In calm times
they are a little too narrow. The page shows the record of each range, and warns when it has been too narrow.

## Speed

Medians on simulated prices, with no network in between (`python scripts/benchmark.py`).

| Task | Time |
|---|---|
| Price quote | 5 ms |
| Technical analysis of 500 bars | 38 ms |
| Order preview with risk checks | 17 ms |
| Five agents | 105 ms |
| A full assistant answer | 2.8 s |
| Back-test of 1,500 bars | 0.39 s |
| Price range from 10,000 paths, with its record on the past | 185 ms |
| Weights for four instruments | 64 ms |

Under load (`python scripts/stress_test.py`): 600 requests from 16 callers ran at 73 a second, with a median of
57 ms, 95% within 0.9 s, 99% within 2.3 s, no server errors, and 378 MB peak memory.

On real prices the network counts too. The first question on a new installation takes up to 20 seconds, because price
histories are downloaded. Later ones take 1 to 6 seconds, and up to 13 for "should I buy" or the first look at a new
market.

Before and after: rewriting the trend filter, with the same results, took it from 5.3 ms to 0.29 ms for 600 bars.
Comparing a second volatility model before forecasting made a five-agent run about 50 ms slower.

## Costs

- The software asks no fee.
- Prices: Upstox comes with an Upstox account. Twelve Data and Alpha Vantage have free keys with daily limits.
- AI models are optional. Paid providers bill per use; the application stops calling them after 5 US dollars a day
  unless you change `APEX_AI_DAILY_BUDGET_USD`. A local Ollama model has no per-call fee.
- Hosting is not needed on your own computer. The Render setup uses paid plans.

## Depends on

Python 3.11 or newer and the packages pinned in `requirements.txt`. Tesseract to read text in screenshots. PostgreSQL
only if you choose it. Node.js and Playwright only for the browser test. The terms of each price source.

## Security and testing maturity

In place: Argon2id passwords, lockout, roles and key scopes, data kept per person, a signed audit chain, encrypted
pictures, a strict content policy, request limits, and refusal to start in production without secrets. Missing: email
verification, two-factor sign-in, password reset by email, request limits shared between processes, and any outside
security review.

Tests cover the calculations against known answers and reference libraries, every route, the risk limits both ways,
and thousands of wrong inputs. They do not cover real brokers or models, long running, large data, other browsers, or
real devices.

## Deployment

The container image builds in the GitHub workflow. The Compose setup with PostgreSQL started healthy on the build
machine, from images built without Tesseract because its download was blocked there. Nothing has been deployed. A
server needs HTTPS in front, the two secrets, and backups ([DEPLOYMENT.md](DEPLOYMENT.md)).

## Gaps before wider use

1. Only the builder has reviewed the code.
2. It has not run on macOS, a home Windows PC, or a real phone.
3. It has not run for days at a time.
4. The price sources have been used for hours, not weeks.
5. No AI model has been tried.
6. The repository has no licence file.

[KNOWN_LIMITATIONS.md](../KNOWN_LIMITATIONS.md) has the full list.
