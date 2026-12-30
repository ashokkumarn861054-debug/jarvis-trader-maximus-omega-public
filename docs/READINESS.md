# Readiness

How far this build can be relied on, as of 30 December 2026. Every check with its command, outcome, and versions is in
[VERIFICATION_REPORT.md](VERIFICATION_REPORT.md), which is made from the results. No valuation of the software is given.

## Short answer

| Use | Ready? |
|---|---|
| Research and paper trading on your own computer | Yes, with the gaps below |
| A server for you alone, behind HTTPS | Not tried on a real host |
| A server for other people | No. Free data plans are for personal use, and email addresses are not checked |
| Real orders | Built and switched off. Tested against a pretend broker only, never with a real or practice account. See [LIVE_EXECUTION_POLICY.md](LIVE_EXECUTION_POLICY.md) |
| Answers of AI models | Built, never asked for real. Everything works without one |

## What works

- Prices from named sources or your own files, with source, age, and one word for their state, and "no data" when there
  is none. Every listed Indian share, fund, index, and future is known.
- Headlines of eight official publishers and the official calendar of 2027.
- Technical, statistical, volatility, portfolio, and risk calculations, run by 130 agents and an assistant.
- A strategy lab with charges, overnight costs, unseen-data and luck checks, and paper trials.
- A paper account with a ledger, stops, an independent risk layer, and an emergency stop.
- Broker accounts and real orders behind one gateway, an AI council, and voice: against stand-ins.
- Sign-in, roles, API keys, an authenticator app, a signed audit log, daily backups, and a list of what needs attention.
- A web page that works at phone width and can be installed, and a hologram for the Windows desktop.

[PROJECT_COMPLETION_STATE.md](../PROJECT_COMPLETION_STATE.md) lists each requirement and its evidence.

## What was checked

[VERIFICATION_REPORT.md](VERIFICATION_REPORT.md) has the tests, counts, coverage, versions, and the answers of the real
price and news sources. The levels it uses are explained in [TESTING.md](TESTING.md#what-a-passing-test-proves). On
GitHub, a fresh Linux builds the container image, and Windows Server 2025 with Python 3.15 runs `start.bat` twice, uses
the connection for the Claude app, draws and measures the desktop companion, and runs the tests that need neither
PostgreSQL nor a browser.

| Outside service | Checked |
|---|---|
| Upstox (prices and the list of instruments) | Real calls from 28 to 30 December 2026, also while the exchange was open |
| Binance, Kraken, Coinbase | Real calls on 29 and 30 December 2026: every listed pair and bar length, quotes, order books, trades, and Binance's live stream |
| European Central Bank, through Frankfurter | Real calls on 29 and 30 December 2026: daily rates for 18 currency pairs |
| Eight official news feeds | Real calls on 30 December 2026 |
| Twelve Data, Alpha Vantage | Real calls on 28 December 2026, with their public demo keys |
| Anthropic, OpenAI, Gemini, Perplexity, Ollama | Not called; tested against stand-ins |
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

Medians on simulated prices, with no network in between, on 30 December 2026 with 4 processors, Linux, and Python 3.11
(`python scripts/benchmark.py`). What it needs on two cores is in
[VERIFICATION_REPORT.md](VERIFICATION_REPORT.md#what-it-needs-from-a-computer).

| Task | Time |
|---|---|
| Price quote | 4 ms |
| Technical analysis of 500 bars | 37 ms |
| Order preview with risk checks | 16 ms |
| Five agents | 95 ms |
| A full assistant answer | 2.6 s |
| Back-test of 1,500 bars | 0.39 s |
| Price range from 10,000 paths, with its record on the past | 141 ms |
| Weights for four instruments | 54 ms |

Under load (`python scripts/stress_test.py`): 600 requests from 16 callers ran at 74 a second, with a median of
56 ms, 95% within 0.8 s, 99% within 1.7 s, no server errors, and 284 MB peak memory. 27 requests for heavy work were
refused with a request to try again, which keeps the others quick.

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
pictures and broker keys, an authenticator app for real orders, a strict content policy, request limits, packages by
checksum, a [threat model](security/THREAT_MODEL.md), and refusal to start in production without secrets. Missing: email
verification, a second factor for the sign-in itself, password reset by email, request limits shared between processes,
and any outside security review.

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
4. The price sources have been used for days, not weeks.
5. No AI model, broker account, or practice account has been tried.
6. The repository has no licence file.

[KNOWN_LIMITATIONS.md](../KNOWN_LIMITATIONS.md) has the full list.
