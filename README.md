# APEX-QUANTUM TRADING SYSTEM 5.0.0

Market research and paper trading that you run on your own computer. It shows prices with their source and age, runs
130 analysis agents, back-tests strategies with charges and spread included, and keeps a paper account behind an
independent risk layer. It was called JARVIS TRADER before version 5; JARVIS is still the name of its assistant.

**It trades made-up money on paper unless you decide otherwise.** Real orders exist as a feature and are switched off:
they need your own broker account, a setting, a permission that ends after some hours, and your confirmation for every
single order. Nothing in it can predict prices. What it shows is research, not financial advice.

## Quick start

Install Python 3.11 or newer. Then **on Windows, double-click `start.bat`**; on macOS and Linux, run
`python3 start.py`. The first start installs what is needed, asks one question about Indian prices, and opens the
application in your browser. By hand it is:

```bash
python -m venv .venv && . .venv/bin/activate      # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m apps.api                                 # then open http://127.0.0.1:8000
```

Register (the first account is the administrator). Indian shares and indices need a yes to that question, or
`APEX_UPSTOX_PRIVATE_USE_ACK=true` in a file called `.env`: it confirms you hold an Upstox account and use its prices
only for yourself. More in [docs/INSTALLATION.md](docs/INSTALLATION.md).

**The hologram on your desktop:** with the application running, double-click `companion.bat`
([docs/desktop/DESKTOP_COMPANION.md](docs/desktop/DESKTOP_COMPANION.md)).

With the server running, `python examples/first_analysis.py --email you@example.com` asks the assistant about
RELIANCE and previews a paper order from the command line.

## What it does

- **Prices** from Upstox (India), Binance, Kraken, and Coinbase (crypto), the European Central Bank (daily currency
  rates), Twelve Data, Alpha Vantage, or your own CSV and NSE/BSE daily files. A missing price is reported as
  missing, never filled in.
- **Analysis**: 130 agents in ten areas, from trend and volatility to portfolio risk, each saying what data it lacks.
  An assistant picks the agents, combines their views, and shows disagreement. Asked how far a price could move, it
  gives a range and says how often such a range held.
- **Strategy lab**: 14 built-in strategies and your own rules, tested on data kept unseen, with costs. A price range
  follows how nervous the market is now and shows how often such a range held before.
- **Paper trading** in rupees or dollars with a ledger, charges, stops, a journal, and an emergency stop.
- **Broker accounts**: Upstox, Zerodha, Alpaca, and OANDA practice, behind one order gateway with 50 checks. Tested
  with stand-ins only, because a real test needs your account.
- **News and official dates**: headlines of eight official feeds (RBI, SEBI, the US Federal Reserve, the ECB, the Bank
  of England, and the US Bureau of Economic Analysis) with source, time, and what is confirmed, and the 2027 calendar
  of rate decisions, inflation, and growth figures.
- **Chart pictures**: drop in a screenshot of a chart. It finds the instrument and the dates in real prices, draws what
  it read over the picture, and names candles that differ ([how, and how well](docs/CHART_PICTURES.md)).
- **Alerts** and a signed audit log.
- **Use it from Claude**: an MCP connection gives the Claude app the prices, agents, back-tests, and your paper
  account as tools, without an API key from Anthropic. It has no tool that places an order.
- **AI council**: JARVIS (ChatGPT), ULTRON (Claude), OPTIMUS PRIME (Gemini), and BUMBLEBEE (Perplexity) answer the same
  question next to the local agents. Each sentence is checked against the evidence, and disagreement is shown. Every
  model is optional and needs your own key.
- **Voice**: hold the microphone button on any page and speak. A spoken order only fills in the form.
- **Desktop companion**: a small hologram above your windows with states, alerts, and answers. It cannot trade.

## What you can ask

Type a question on the page Ask JARVIS, or in the search box of any page. No AI key is needed.

| For example | What comes first |
|---|---|
| How is Nifty today? | The price and the change since the previous close, then the checks |
| How is the market today? Top gainers today | The main markets, or your watchlist by its change |
| Should I buy Reliance? | What speaks for it and against it, and at most a paper order to consider |
| Which is better, TCS or Infosys? | Both with the same figures, side by side |
| How far could Bitcoin move in a week? | A range, and how often such ranges held in the past |
| What is the news on TCS? What did RBI announce? | The reports with their publishers, and the dates ahead |
| When is the next holiday? Is the US market open? | The hours and the holidays, with the time in India |
| When does the Nifty future expire? What is its lot size? | The contract that ends next, from the exchange's list |
| How is my paper account doing? Did my order go through? | Your figures, or what became of the order |
| What is a stop loss? How do I start? | A short explanation in plain words |

A misspelled name is asked about and never guessed. The assistant cannot place an order, and it says so.

## What updates by itself

While the program runs, nothing has to be clicked. Coming back to the page from another tab reads everything again at
once.

| What | How often |
|---|---|
| Crypto prices and charts | Every few seconds, all day |
| Indian shares, indices, funds, and futures | Once a minute from 9:15 AM to 3:30 PM in India, about a minute behind |
| Currencies without a key | Once a day |
| Official news | Each feed every 15 to 60 minutes, on an open page within 5 more minutes |
| News of the Indian shares on your watchlist | About every 15 minutes, with your own Upstox account signed in |

## What needs something from you

| For | You need |
|---|---|
| Indian shares | An Upstox account, and the confirmation above |
| Crypto, and one currency rate a day | Nothing |
| US shares, and currencies during the day | A free Twelve Data or Alpha Vantage key |
| AI-written answers | An API key from Anthropic (`APEX_ANTHROPIC_API_KEY`), OpenAI, or Google, or a local Ollama |
| Real orders | Your own account at Upstox or Zerodha, an authenticator app, and [these steps](docs/LIVE_EXECUTION_POLICY.md). Never tried on a real account yet |

## How far it is verified

[The verification report](docs/VERIFICATION_REPORT.md) is made from the test results and says what they prove and what
only you can test. [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) lists what is missing,
[docs/READINESS.md](docs/READINESS.md) what was tried on real prices, and
[PROJECT_COMPLETION_STATE.md](PROJECT_COMPLETION_STATE.md) the state of each requirement.

## Documentation

| Guide | About |
|---|---|
| [Installation](docs/INSTALLATION.md), [Configuration](docs/CONFIGURATION.md) | Running it and every setting |
| [Architecture](docs/ARCHITECTURE.md), [Database](docs/DATABASE.md), [API](docs/API.md) | How it is built |
| [Markets and sources](docs/MARKETS.md) | What prices exist and their terms |
| [Agents](docs/AGENTS.md), [AI models](docs/AI_MODELS.md), [Claude and other AI apps](docs/MCP.md) | The 130 agents, optional models, and the MCP connection |
| [Strategies](docs/STRATEGIES.md), [Risk](docs/RISK.md) | Back-testing, limits |
| [Brokers](docs/BROKERS.md), [Live execution policy](docs/LIVE_EXECUTION_POLICY.md) | What each broker offers, and how an order may reach one |
| [Desktop companion and voice](docs/desktop/DESKTOP_COMPANION.md) | The hologram, its pairing, and where speech goes |
| [Security](docs/SECURITY.md), [Threat model](docs/security/THREAT_MODEL.md), [Data flow and trust](docs/DATA_FLOW_AND_TRUST_BOUNDARIES.md) | What protects you, and what does not |
| [Testing](docs/TESTING.md), [Development](docs/DEVELOPMENT.md) | How it is checked and changed |
| [Deployment](docs/DEPLOYMENT.md), [Operations](docs/OPERATIONS.md) | Servers, backups, upgrades, problems |
