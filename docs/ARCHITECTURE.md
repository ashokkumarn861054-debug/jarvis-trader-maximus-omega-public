# Architecture

One Python application, one database, and a web page it serves itself. It runs on one computer or in one container. The
desktop companion and the connection for the Claude app are programs of their own that talk to it.

```mermaid
flowchart TB
  subgraph clients["Who uses it"]
    web["Workstation in the browser<br/>apps/web"]
    comp["Desktop companion<br/>apps/companion"]
    mcp["Connection for the Claude app<br/>apps/mcp"]
  end
  api["Server: sign-in, permissions, limits<br/>apps/api"]
  subgraph read["Knowing"]
    md["Prices<br/>market_data, markets"]
    news["News and official dates<br/>news"]
    quant["Mathematics<br/>quantitative, intelligence"]
  end
  subgraph think["Proposing"]
    agents["130 agents and a coordinator<br/>agents"]
    council["AI council<br/>council, ai_gateway"]
    lab["Strategy lab and trials<br/>research"]
  end
  subgraph act["Deciding and acting"]
    risk["Risk authority<br/>risk"]
    paper["Paper account<br/>execution/paper"]
    gate["Order gateway<br/>execution/gateway"]
  end
  brokers["Broker accounts<br/>brokers, adapters"]
  db[("Database and<br/>encrypted files")]
  jobs["Background jobs<br/>jobs, apps/worker"]
  web --> api
  comp --> api
  mcp --> api
  api --> read
  api --> think
  api --> act
  read --> think
  think -.->|"proposal"| act
  risk --> paper
  risk --> gate
  gate --> brokers
  jobs --> read
  jobs --> act
  act --> db
  read --> db
  think --> db
```

A dotted line decides nothing. What crosses each border, and who may decide what, is in
[DATA_FLOW_AND_TRUST_BOUNDARIES.md](DATA_FLOW_AND_TRUST_BOUNDARIES.md).

## Folders

| Folder | What it holds |
|---|---|
| `apps/api` | The web server, its routes, and the container that wires the services together |
| `apps/web` | The workstation: plain HTML, CSS, and JavaScript modules with a chart engine of their own, under a strict content policy |
| `apps/companion` | The hologram for the Windows desktop. It uses nothing of the server's code and can only ask and draft ([DESKTOP_COMPANION.md](desktop/DESKTOP_COMPANION.md)) |
| `apps/mcp` | The connection for Claude and other AI apps: a client of the API with a key of its own ([MCP.md](MCP.md)) |
| `apps/worker` | The background jobs as their own process |
| `core` | Settings, shared types, money arithmetic, cryptography, guards, log, metrics, and trace |
| `services` | One folder per area, below |
| `adapters/brokers` | Upstox, Zerodha, Alpaca, and OANDA behind one interface ([BROKERS.md](BROKERS.md)) |
| `infrastructure` | Database models and migrations, backups, the Dockerfile, the Compose file, and the Render blueprint |
| `scripts` | Checks, measurements, generated pages, backups, and accounts from the command line |

| In `services` | What it does |
|---|---|
| `market_data` | Asks the price sources, checks and labels every value, sets doubtful prices aside, streams, stores, imports |
| `markets` | Instruments, names, calendars, sessions, currencies, and which route the rules of a country allow |
| `news` | Official feeds, the calendar of dates, company news from a broker account, and contradictions between sources |
| `quantitative`, `intelligence` | Indicators, statistics, volatility, portfolio weights, price ranges, and models |
| `research` | Strategies, back-tests with costs, luck checks, saved versions, and paper trials |
| `agents` | The 130 agents, their limits, queues, and history, and the coordinator ([AGENTS.md](AGENTS.md)) |
| `ai_gateway`, `council` | The AI providers, budget, and answer checks; the four identities and how their views are compared ([AI_MODELS.md](AI_MODELS.md)) |
| `risk` | The one place that approves or refuses a position ([RISK.md](RISK.md)) |
| `execution` | Charges, fills, the paper account, and the order gateway for real accounts |
| `brokers` | Connections, encrypted tokens, permits, and comparison with what the broker says |
| `companion` | Pairing codes and the few things a companion may do |
| `accounts`, `monitoring`, `jobs` | People and keys; health and findings; what runs in the background and who runs it |
| `ocr`, `vision` | Text, candles, scale, and averages in pictures of charts, compared with real prices ([CHART_PICTURES.md](CHART_PICTURES.md)) |

## Rules the design keeps

- **A price is never made up.** If no source can answer, the request fails and says what each source said. Simulated
  prices exist only when switched on and are labeled on every value.
- **The risk authority decides every new position** and signs its approval. The paper venue and the order gateway refuse
  an order without one. It imports nothing from agents, strategies, or models, and a test reads the imports.
- **Agents, strategies, and AI models propose; they cannot act.** None of them can reach a broker, and a model's
  numbers must come from the evidence it was given.
- **One way to a broker.** Only the order gateway holds permits, each for one order, used once.
- **An unclear order is never sent again.** The gateway asks the broker what happened, and refuses new orders for that
  account until it knows.
- **Every change of consequence is recorded** in a hash-chained, signed audit log.

## One paper order, start to finish

1. `POST /api/v1/demo/orders` with an idempotency key. The caller needs the `demo` permission.
2. The paper engine gets a current quote and the account's state.
3. The risk authority runs its checks and returns a signed decision.
4. The venue verifies the signature, applies spread, slippage, impact, and charges, and records the fill.
5. The ledger, the position, and the audit log change in one transaction.

## One real order, start to finish

Off by default. The operator allows it in the settings file, and the owner of the account in the page, with password and
authenticator code. Then:

1. A draft is made by a person, or proposed by a strategy, the companion, or a voice command.
2. The gateway compares the account with the broker, gets a fresh price, and asks the risk authority.
3. The confirmation shows broker, account, instrument, side, quantity, type, limit, value, risk, and charges. A person
   confirms exactly that.
4. The order is recorded, then sent once with a single-use permit.
5. Its states come from the broker, are stored one by one, and are compared until they agree.

[LIVE_EXECUTION_POLICY.md](LIVE_EXECUTION_POLICY.md) has every condition. No real order has been sent so far.

## One question, start to finish

1. `POST /api/v1/assistant/ask`. The coordinator works out the task and the instrument by rules, or with a model if
   one is set up.
2. The chosen agents run in two queues, quick and heavy, with time limits. One that fails or lacks data says so.
3. The coordinator combines their views, counts disagreement, and may prepare a paper order without placing it.
4. If a model wrote the text, it is checked against the evidence. The answer and every agent run are stored.

The AI council works on the same evidence, asked separately of each AI provider that has a key, and shows where the
members differ. Without any key, both run on the application's own rules.

## Failing on purpose

| When this fails | The application |
|---|---|
| A price source | Asks the next one, pauses the failing one, and names both. Without any source there is no price |
| A price that jumps or contradicts itself | Sets it aside and marks the instrument, so that no order uses it |
| An AI provider, or its budget is used up | Uses the next one, or its own rules, and says so |
| An agent | Reports that agent as failed, and pauses it after repeated failures |
| The broker's answer to an order | Treats the order as unclear and asks, without sending it again |
| The database is full or slow, a job stops, or memory runs low | Lists it under **Needs attention** with what to do ([OPERATIONS.md](OPERATIONS.md)) |

## Scale

The server is a single process by design. Rate limits and sign-in lockouts are counted per process, and a price feed
or job takes a database lease so two processes do not do it twice. With PostgreSQL, several web processes can
share the data; SQLite suits one person on one machine. Heavy work has its own short queue, and large packages load
when they are first needed, so that two processor cores and about 400 MB of free memory are enough. Measured figures are
in [VERIFICATION_REPORT.md](VERIFICATION_REPORT.md).
