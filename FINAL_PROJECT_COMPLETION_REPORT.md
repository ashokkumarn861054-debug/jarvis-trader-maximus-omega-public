# Final report: APEX-QUANTUM TRADING SYSTEM 5.0.0

30 December 2026. **State: release candidate.** It is built and tested on Linux and Windows with labeled stand-ins, and
with real prices and news. It has never met a broker account, a practice account, or an AI model, and no real order was
ever sent. Nothing is merged, published, or deployed: that is your decision.

## 1. Completed

| Area | What is there | State |
|---|---|---|
| Name | APEX-QUANTUM everywhere. Accounts, settings, and folders of JARVIS TRADER keep working; JARVIS is still the assistant | Locally verified |
| Workstation | Mission control, up to four linked charts with an engine of its own, 21 indicators, drawings, market map, risk center, dark and light, phone width | Locally verified, in a real browser |
| Prices | Every listed Indian share, fund, index, and future; crypto; currencies. One word for the state of each price, its way from the source, and doubtful prices set aside | Live, reading only |
| News | Eight official feeds with source, time, and what is confirmed; contradictions; the official calendar of 2027 | Live, reading only |
| Chart pictures | A screenshot of a chart is found in real prices, with its instrument, bar size, and dates; averages are named, changed candles too, and everything read is drawn over the picture | Locally verified, and with real prices on this program's own charts |
| Broker accounts | Upstox, Zerodha, Alpaca, and OANDA behind one interface, each saying only what it can do | Locally verified |
| Real orders | One gateway with 50 checks, a permission that ends, a confirmation for each order, every order state, no second sending of an unclear order, comparison with the broker, emergency stops | Locally verified. Off by default |
| AI council | JARVIS (ChatGPT), ULTRON (Claude), OPTIMUS PRIME (Gemini), BUMBLEBEE (Perplexity), asked separately; each claim is measured against the evidence | Locally verified |
| Agents | 130, each with its version, permissions, budget, and test, and a command center | Locally verified, and run on real prices |
| Strategy lab | Overnight costs, settings judged on data kept unseen, and a paper trial of 90 days before a strategy may be named in a real order | Locally verified |
| Voice and companion | Questions by voice on every page; a small hologram for the Windows desktop with a key that can only read and ask | Locally verified, drawn and measured on Windows Server |
| Security | Threat model of 14 attacks, authenticator app for real orders, encrypted broker keys, packages installed by checksum | Locally verified |
| Operations | What needs attention and what to do, a trace by reference, daily backups, restore by double-click, a runbook | Locally verified |
| A modest computer | Starts in about 2 seconds and needs about 240 MB on two cores, without a graphics card | Measured |

Each requirement with its files and proof is in [PROJECT_COMPLETION_STATE.md](PROJECT_COMPLETION_STATE.md), and the
changes are in [CHANGELOG.md](CHANGELOG.md).

## 2. Evidence

[docs/VERIFICATION_REPORT.md](docs/VERIFICATION_REPORT.md) is made from the result files and holds every command, its
outcome, the counts, the versions, and the coverage. In short:

| Command | What it shows |
|---|---|
| `python scripts/verify.py` | Formatting, lint, types, security rules, known advisories, migrations up and down, every test with PostgreSQL and a real browser, coverage, and the running server |
| `python scripts/check_sources.py` | The real price and news sources, reading only |
| `python scripts/measure_pc.py --cores 2` | Start, memory, and speed as on a small computer |
| `python scripts/measure_chart_reader.py` | How often a chart picture is read right |
| GitHub, on every push | The same on a fresh Linux with a container build, and on Windows Server: `start.bat` twice, the connection for the Claude app, the companion, and the tests |

Levels reached: L0 and L1 for everything, L3 for prices and news. **L2 (a practice account) and L4 (a real order) were
not reached.**

"Verified" means that a part does what it says. It does not mean that it predicts anything: for Reliance, TCS, and
Bitcoin, no strategy, agent, or model here did better than chance on real prices, and the application says so.

## 3. Not completed

- An order at a practice account, and a real order.
- A question to a real AI model, and news of single companies through a real Upstox sign-in.
- Speech with a person's voice, and the hologram beside a person's own windows.
- Chart pictures from other programs, such as TradingView, and charts without green and red candles.
- A home Windows PC, macOS, and real phones. GitHub's Windows Server is the nearest that was tried.
- Back-tests of options and futures, because no free source has their history.
- Email verification, a second factor for the sign-in itself, and password reset by email.
- A review by someone other than the builder, and weeks of running without a break.

## 4. Blockers

| For | Exactly what is missing |
|---|---|
| A practice order | A free practice account at OANDA or a paper account at Alpaca, and its key, entered on the Brokers page |
| Real orders in India | An account at Upstox or Zerodha, an app registered there, and a fixed internet address registered with the broker (a SEBI rule) |
| AI answers | An API key of Anthropic, OpenAI, Google, or Perplexity, in the settings file. Each question costs money there |
| US shares, and currencies during the day | A free key of Twelve Data or Alpha Vantage |
| A server that runs all day | A hosting account, and your approval to deploy and to spend |
| A license for others to use the code | Your choice of one |

Keys belong in the settings file or on the Brokers page, never in a chat ([how](docs/CONFIGURATION.md)).

## 5. Risk

- **Money.** The first real order you confirm is also the first real test of a broker adapter. Practice first, and use
  the smallest quantity. Between a fill and its stop-loss at Upstox and Zerodha nothing limits the loss, because these
  brokers cannot attach one.
- **Data.** Prices were read for days, not months. Free sources can change or stop, and their terms are for personal use.
- **Security.** Nobody outside this project has tested it. It is made for one person on their own computer. Before you
  open it to a network, read [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
- **Law.** The rules for a person in India come from public pages and are not legal advice. A route that is not clearly
  allowed is closed.
- **Operation.** The computer has to stay on for stops of the paper account, alerts, and comparison with a broker.

[KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) has the full list.

## 6. Next action

1. Download the newest version, unpack it, and double-click `start.bat`. An account from before is found
   ([how to update](docs/INSTALLATION.md#windows)).
2. Go through [what only a person can test](docs/VERIFICATION_REPORT.md#what-only-a-person-can-test), from top to bottom.
3. Have someone else read [pull request 1](https://github.com/ashokkumarn861054-debug/jarvis-trader-maximus-omega-public/pull/1)
   before you merge it into `main`.
4. The most valuable next proof is a practice account: it takes the order gateway from L1 to L2.
