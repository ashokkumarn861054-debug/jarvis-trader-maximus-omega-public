# Verification report

APEX-QUANTUM 5.0.0, checked on 2026-12-31 06:08 UTC at commit `025eb54035e0`. This page is made from the files in `docs/evidence` by `python scripts/build_verification_report.py`; no number is typed by hand.

## How far each kind of proof goes

| Level | What it means | Result |
|---|---|---|
| L0 | Rules and calculations on their own, and checks of the files | 1,356 tests passed, and formatting, lint, types, and security rules are clean |
| L1 | Parts working together, with stand-ins for everything outside | 1,413 tests passed |
| L2 | A provider's practice or sandbox account | **Not reached.** No practice account was available |
| L3 | Real outside services, reading only | 19 of 19 questions to real sources answered on 2026-12-30 |
| L4 | Real orders with real money | **Never.** This software has not sent one real order |

No test failed.

A stand-in proves that our side is right. It does not prove that a broker or an AI provider answers the way its documentation says.

## Commands and outcomes

`python scripts/verify.py --parts 4 --save-times` runs them all, in 248 seconds on the computer below.

| Check | Command | Outcome | What it said |
|---|---|---|---|
| format | `ruff format --check .` | passed | 413 files already formatted |
| lint | `ruff check .` | passed | All checks passed! |
| types | `mypy core services adapters infrastructure apps scripts start.py` | passed | Success: no issues found in 261 source files |
| secrets in the files | `python -m scripts.security_scan` | passed | SECURITY_SCAN_PASS tracked_secrets=0 live_trading_enabled=False installed_packages=114 |
| security rules | `bandit -q -r core services adapters infrastructure apps scripts` | passed | nothing found |
| known vulnerabilities | `pip-audit -r requirements.txt --no-deps --disable-pip --ignore-vuln CVE-2026-137940` | passed | No known vulnerabilities found, 1 ignored |
| web scripts | `node --check on every file of apps/web` | passed | 45 files |
| migrations | `python -m scripts.migrate; alembic downgrade base; alembic upgrade head` | passed | up, down, and up again |
| all tests together | `pytest` | passed | 2771 of 2771 tests ran, 0 failed, 2 skipped |
| coverage | `coverage report` | passed | TOTAL 28830 1338 95% |
| the running server | `python -m scripts.live_smoke_test` | passed | SMOKE_PASS version=5.0.0 agents_run=15 connection_tools=12 audit_events=4 |

**Counts.** 2,771 tests: 2,769 passed, 0 failed, 2 left out.

- Left out: `tests.companion.test_hologram::test_windows_reads_a_sentence_and_tells_each_word: the voices are a part of Windows`
- Left out: `tests.companion.test_hologram::test_starting_with_windows_is_turned_on_and_off: this is about the sign-in of Windows`

**Coverage** is the share of code lines that ran during the tests. coverage.py measures it over `apps`, `core`, `services`, `adapters`, and `infrastructure`. The scripts, the web pages, and the companion's own process are not in it. A line that ran is not yet a line that is right.

**Security.** bandit (rules for Python), a scan for keys and passwords in the files, and pip-audit (published advisories for every pinned package). One advisory, CVE-2026-137940, is accepted with its reason in [SECURITY.md](SECURITY.md). What each kind of attack meets is in [THREAT_MODEL.md](security/THREAT_MODEL.md).

## Environment

| Part | Version |
|---|---|
| Python | 3.11.18 |
| system | Linux-6.18.44-fc-v5796-x86_64-with-glibc2.39 |
| processors | 4 |
| Node.js | v22.24.0 |
| PostgreSQL | used |
| fastapi | 0.169.1 |
| pydantic | 2.14.4 |
| sqlalchemy | 2.1.10 |
| numpy | 2.4.6 |
| scipy | 1.17.1 |
| scikit-learn | 1.9.1 |
| xgboost-cpu | 3.2.0 |
| httpx | 0.29.0 |
| pytest | 9.2.0 |

GitHub repeats the checks on every push, on Linux with Python 3.11 and on Windows Server with the newest Python: [results](https://github.com/ashokkumarn861054-debug/jarvis-trader-maximus-omega-public/actions).

## Outside services that answered

`python scripts/check_sources.py`, 2026-12-30 20:06 UTC. It only reads.

| Kind | Source | Answer | Time |
|---|---|---|---|
| prices | Upstox market data | RELIANCE.NS: 1,220.7 INR at 2026-12-30 10:10 UTC (historical); 60 daily bars up to 2026-12-30, quality 99 of 100 | 694 ms |
| prices | Upstox market data | TCS.NS: 2,432.4 INR at 2026-12-30 10:10 UTC (historical); 60 daily bars up to 2026-12-30, quality 99 of 100 | 607 ms |
| prices | Binance public market data | BTCUSDT: 48,412.6 USDT at 2026-12-30 20:06 UTC (live); 60 daily bars up to 2026-12-29, quality 100 of 100 | 1022 ms |
| prices | Binance public market data | ETHUSDT: 1,561 USDT at 2026-12-30 20:06 UTC (live); 60 daily bars up to 2026-12-29, quality 100 of 100 | 328 ms |
| prices | Kraken public market data | BTCUSD: 48,357.9 USD at 2026-12-30 20:06 UTC (live); 60 daily bars up to 2026-12-29, quality 100 of 100 | 1044 ms |
| prices | Kraken public market data | ETHUSD: 1,559.21 USD at 2026-12-30 20:06 UTC (live); 60 daily bars up to 2026-12-29, quality 100 of 100 | 1992 ms |
| prices | Coinbase Exchange public market data | BTCUSD: 48,353 USD at 2026-12-30 20:06 UTC (live); 60 daily bars up to 2026-12-29, quality 100 of 100 | 314 ms |
| prices | Coinbase Exchange public market data | ETHUSD: 1,559.06 USD at 2026-12-30 20:06 UTC (live); 60 daily bars up to 2026-12-29, quality 100 of 100 | 37 ms |
| prices | European Central Bank (via Frankfurter) | EURUSD: 1.0662 USD at 2026-12-29 22:00 UTC (historical); 60 daily bars up to 2026-12-29, quality 83 of 100 | 340 ms |
| prices | European Central Bank (via Frankfurter) | USDINR: 93.57 INR at 2026-12-29 22:00 UTC (historical); 60 daily bars up to 2026-12-29, quality 83 of 100 | 62 ms |
| agreement | BTCUSD on Kraken and Coinbase | 0.010% apart |  |
| agreement | ETHUSD on Kraken and Coinbase | 0.010% apart |  |
| live stream | Binance public market data | BTCUSDT: 5 prices in 6 seconds |  |
| news | RBI press releases | 10 headlines | 417 ms |
| news | RBI notifications | 10 headlines | 2703 ms |
| news | SEBI: releases, circulars, and orders | 15 headlines | 1160 ms |
| news | US Federal Reserve: releases | 12 headlines | 323 ms |
| news | US Federal Reserve: speeches | 5 headlines | 123 ms |
| news | US economic figures | 6 headlines | 635 ms |
| news | European Central Bank | 15 headlines | 747 ms |
| news | Bank of England | 16 headlines | 435 ms |

## Outside services that could not be used

| Service | What is missing | What was tested instead |
|---|---|---|
| Claude, ChatGPT, Gemini, Perplexity | An API key of each, which costs money per question | Adapters, budget, failures, and answer checks, with the documented message shapes |
| Ollama (a model on your own computer) | A computer with Ollama installed | The adapter, with its documented message shape |
| Upstox, Zerodha | Your account, an app you register with the broker, and a fixed internet address | Sign-in, orders, all order states, and comparison of accounts, against a pretend broker |
| Alpaca, OANDA | A free paper or practice account and its key | The same, against a pretend broker |
| Twelve Data, Alpha Vantage | A free key. In December 2026 only their public demo keys were tried | The adapters, with recorded answers |
| Company news and dates from Upstox | A real Upstox sign-in | The reader, with the documented message shape |
| macOS, Windows 11 at home, real phones | Such a device | GitHub's Windows Server with the newest Python, and a browser set to a phone's size |
| Speech | A person with a microphone | Commands, permissions, and interruption, with written sentences |

## Reading chart pictures

`python scripts/measure_chart_reader.py`, 2026-12-31 05:55 UTC. Charts of made-up prices were drawn in the manner of common charting programs, read back, and compared with those prices. Then one candle was changed by 5% or 8%, twice for each chart. [CHART_PICTURES.md](CHART_PICTURES.md) says how it works.

| Kind of chart | Found | Candles that agree | Not clear | Wrongly called different | Changes named |
|---|---|---|---|---|---|
| Only candles | 10 of 10 | 900 | 0 | 0 | 20 of 20 |
| Three averages | 10 of 10 | 900 | 0 | 0 | 20 of 20 |
| Dark, with volume, averages, and the last price | 10 of 10 | 900 | 0 | 0 | 20 of 20 |
| Outlined candles, averages, volume | 10 of 10 | 900 | 0 | 0 | 20 of 20 |
| Logarithmic scale | 10 of 10 | 900 | 0 | 0 | 18 of 20, 2 not clear |
| Narrow candles, averages | 10 of 10 | 2,489 | 11 | 0 | 19 of 20, 1 not clear |
| Compressed (JPEG 80), averages | 10 of 10 | 848 | 49 | 0 | 20 of 20 |
| Made smaller (60%), averages | 10 of 10 | 1,212 | 22 | 0 | 20 of 20 |
| Band in the color of the candles | 10 of 10 | 886 | 14 | 0 | 20 of 20 |
| The same, dark, with averages and volume | 10 of 10 | 886 | 14 | 0 | 20 of 20 |
| The same, narrow candles | 10 of 10 | 2,351 | 144 | 3 | 20 of 20 |
| The same, wide candles | 10 of 10 | 618 | 2 | 0 | 20 of 20 |
| The same, compressed (JPEG 85) | 10 of 10 | 836 | 55 | 8 | 19 of 20, 1 not clear |
| The same, made larger (150%) | 10 of 10 | 1,197 | 50 | 3 | 19 of 20, 1 not clear |
| The same, candles that touch each other | 10 of 10 | 1,665 | 181 | 8 | 20 of 20 |
| Uneven distances of 7 or 8 points, outlined | 10 of 10 | 1,330 | 0 | 0 | 20 of 20 |
| Blurred and grainy | 10 of 10 | 902 | 24 | 0 | 17 of 20, 3 not clear |
| Lines two points thick, as on a phone | 10 of 10 | 660 | 0 | 0 | 20 of 20 |

## What it needs from a computer

`python scripts/measure_pc.py` starts the real server with simulated prices and measures it. It uses no graphics card. The Linux column was measured on this build machine. The Windows column was measured on GitHub's hosted Windows machine, with the script set to two cores; a home Windows PC is not measured yet.

|  | Linux 6.18.44-fc-v5796, 2 cores, Python 3.11.18 | Windows 2025Server, 2 cores, Python 3.15.3 |
|---|---|---|
| From start to ready | 1.8 s | 4.1 s |
| Memory after the start | 239 MB | 227 MB |
| Memory after agents, a back-test, and the assistant | 302 MB | 274 MB |
| Memory after 30 seconds of hard work | 382 MB | 328 MB |
| One processor core while nobody asks | 0.4% | 0.3% |
| First assistant answer | 2,402 ms | 3,147 ms |
| First back-test of 1,500 bars | 401 ms | 444 ms |
| A price while strategy tests and agents run, typical | 17 ms | 13 ms |
| The same, 95 of 100 are faster than | 55 ms | 43 ms |

## Known defects and risks

No failing test and no open defect is known at this commit. What the software does not do, does only roughly, or has not been checked is listed in [KNOWN_LIMITATIONS.md](../KNOWN_LIMITATIONS.md). The largest risks:

- The first real order you confirm is also the first real test of a broker adapter.
- Prices have been read for days, not months. A source can change its answers without notice.
- No person outside this project has reviewed the security.
- No strategy or model here has shown an advantage over chance on real prices.

## What only a person can test

|  | Do this | It works when |
|---|---|---|
| **Start on your Windows PC** | Double-click `start.bat`. The browser opens and the first account is yours. | Mission Control shows, and System has nothing red. |
| **Prices** | Open Markets and choose Reliance, then compare the price with your broker's app. | The same price, and the word beside it (live, delayed, historical) is right. |
| **The companion** | Double-click `companion.bat`, press Connect, and allow the code that both show. | The hologram stands on the desktop, moves, hides in the tray, and returns with Windows if you chose that. |
| **Voice** | In Assistant, press the microphone, allow it, and say “What is the price of Reliance?” | The sentence appears as you said it, and an order said aloud becomes only a draft. |
| **Backup** | On System press “Back up now”, close the program, and double-click `restore-backup.bat`. | The list shows the copy, and after YES the account is as it was. |
| **An AI model** | Put one key into the settings file (docs/AI_MODELS.md), start again, and ask the AI council. | The member answers, and the cost of the question is shown. |
| **A practice account** | Connect OANDA practice or Alpaca paper on Brokers, compare it, then send the smallest order. | The order is confirmed on the page, filled at the broker, and the numbers agree. This would be level L2. |
| **The Claude app** | Download the connection file in Settings and open it with the Claude app. | Claude can read prices and your paper account, and has no tool for orders. |
| **A real order** | Only if you decide to. Read docs/LIVE_EXECUTION_POLICY.md first, and use the smallest quantity. | It is the first real order this software has ever sent. This would be level L4. |

## Evidence

- [`docs/evidence/chart-pictures.json`](evidence/chart-pictures.json)
- [`docs/evidence/pc-linux.json`](evidence/pc-linux.json)
- [`docs/evidence/pc-windows.json`](evidence/pc-windows.json)
- [`docs/evidence/sources.json`](evidence/sources.json)
- [`docs/evidence/verify.json`](evidence/verify.json)
- The tests themselves, in `tests`. [TESTING.md](TESTING.md) says what each folder checks.
- [PROJECT_COMPLETION_STATE.md](../PROJECT_COMPLETION_STATE.md): each requirement with its state and proof.
