# Data flow and trust boundaries

What comes in, what goes out, what is kept, and which parts are allowed to decide. The attacks on these borders are in
the [threat model](security/THREAT_MODEL.md), and the parts of the program in [ARCHITECTURE.md](ARCHITECTURE.md).

```mermaid
flowchart LR
  subgraph outside["Outside: never trusted"]
    prices["Price sources"]
    news["Publishers of news"]
    models["AI providers"]
    broker["Your broker"]
  end
  subgraph pc["Your computer"]
    page["Pages in the browser"]
    companion["Desktop companion"]
    claude["Claude app connection"]
  end
  subgraph app["APEX-QUANTUM"]
    gate["Gate: sign-in, permission, limits, origin"]
    data["Market data and news: checks and labels"]
    minds["Agents, strategies, council: proposals only"]
    risk["Risk authority: signs or refuses"]
    orders["Order gateway: draft, checks, confirmation, permit"]
    paper["Paper account"]
  end
  store[("Database, keys, files, backups")]
  prices --> data
  news --> data
  data --> minds
  minds <-->|"cleaned questions and evidence"| models
  page --> gate
  companion --> gate
  claude --> gate
  gate --> minds
  gate --> orders
  minds -.->|"proposal"| orders
  data --> risk
  orders <--> risk
  risk --> paper
  orders ==>|"one permit for each order"| broker
  broker -->|"what really happened"| orders
  app --- store
```

A dotted line is a proposal that decides nothing. The thick line is the only way to a broker.

## Who may decide what

| Part | Trusted with | Never trusted with |
|---|---|---|
| The operator's settings file | Whether real orders are possible at all, the highest amounts, keys of providers | |
| The person who is signed in | Their account, their permission for real orders, each confirmation | Another person's data |
| Risk authority (`services/risk`) | Approving or refusing. It imports nothing from agents, strategies, or models | Placing an order |
| Order gateway (`services/execution/gateway`) | Sending an order, after every check and a confirmation | Skipping a check or repeating an unclear order |
| The broker's answers | What happened to an order, and what is held | Being complete at every moment. They are compared again and again |
| Price sources | A price with a time, after checks | Being right. Jumps and impossible rows are kept apart |
| Agents, strategies, AI council | A view with its evidence, and a proposal | Orders, limits, permissions, secrets |
| AI providers | Wording, and claims that are measured against the evidence | Numbers, prices, decisions |
| News, web pages, pictures, files | Being quoted | Giving instructions, being a source of prices |
| Voice, desktop companion, Claude app, API keys | Asking, and filling in a form | Confirming a real order |

## What comes in

| From | What is done with it before use |
|---|---|
| The browser | Permission of the route, size, form of every field. A change needs the page's own header and origin |
| Prices, history, lists of instruments | Only from fixed hosts, no redirects. Form, plausibility, time, and agreement are checked. Every price gets its source, time, and state. See [MARKETS.md](MARKETS.md) |
| News and official dates | Only from fixed hosts. Markup, hidden characters, and orders to a model are removed. Links must lead to the publisher |
| Pictures | Kind from the first bytes, size, number of pixels. Text in it is treated like a headline |
| Price files | Read as numbers and dates only, with limits for size and rows |
| Answers of AI models | A fixed form, numbers compared with the evidence, claims with a source |
| Answers of a broker | Exact numbers or an error. An unknown state changes nothing and is reported |
| Requests from the Claude app and the companion | A key with few rights. Neither has a way to place, change, or close an order |

## What goes out, and to whom

Nothing is sent to the makers of this program. There is no telemetry and no check for updates. Everything below happens
only when the feature is used, and most of it needs a key or a switch first.

| To | What they get | When, and how to switch it off |
|---|---|---|
| Upstox (prices) | Names of instruments and the period | With `APEX_UPSTOX_PRIVATE_USE_ACK=true` |
| Binance, Kraken, Coinbase | Names of crypto pairs | When one is opened. `APEX_MARKET_DATA_PROVIDERS` lists the sources in use |
| Frankfurter (rates of the ECB) | Two currencies | When a rate is needed. The same setting |
| Twelve Data, Alpha Vantage | Names of instruments, your key | Only with a key |
| Federal Reserve, ECB, Bank of England, BEA, RBI, SEBI | A request for their public feed | Each can be switched off on the News page, all with `APEX_NEWS_SOURCES=false` |
| OpenAI, Anthropic, Google, Perplexity | The question without private parts, the evidence of the agents, figures of the paper account when the question is about it | Only with a key, and within the daily budget. Ollama does the same on your own computer |
| Upstox, Zerodha, Alpaca, OANDA (account) | Your token, your orders, questions about the account | Only after you connect an account |
| The maker of your browser | The sound of your voice, if you choose speech in the browser. Chrome sends it to Google, Edge to Microsoft, Safari to Apple | The page says so first. It can be switched off in Settings |
| Microsoft | The sound, when you use voice typing in the companion | A setting of Windows |
| The Python package index | Names of packages | When the start file installs something |

Each of them also sees your internet address. A real account is never named to an AI model: agents learn only its
state, such as "a stop is on", and no amounts.

## What is kept, and for how long

Everything is on the computer that runs the server, in the data folder (or in PostgreSQL).

| What | How it is protected | How long |
|---|---|---|
| Password, API keys | Argon2id, SHA-256. The originals are not kept | Until changed, revoked, or the account is deleted |
| Broker keys and tokens, authenticator secret | AES-256-GCM, bound to the record | Until you disconnect |
| Pictures of charts | AES-256-GCM, a made-up file name | `APEX_DATA_RETENTION_DAYS`, 90 to begin with |
| Answers of the assistant and the council, runs of agents, use of AI, read notifications | Plain in the database | The same |
| Paper orders, real orders, fills, limits, strategies, tests, alerts, journal | Plain in the database | Until the account is deleted |
| Audit log | Each entry holds the fingerprint of the one before and a signature. People appear as a random identifier | For good. Deleting an account leaves its entries, without the address |
| Prices and lists | Plain. They are not personal | Until removed on the System page |
| Keys that open the encrypted parts | Files in `keys`, readable by your user only, or settings of the server | Until you change them |
| Daily backups | Everything above except the keys | The newest seven |
| Steps under a reference | In memory: names, times, outcomes | Until the server stops |
| Log | Standard output, without secrets | As long as you keep it |

Settings, *Your data* downloads everything of an account and deletes it.

## One real order across the borders

1. A draft comes in over the gate: from the page, the assistant, or a spoken sentence. It can do nothing.
2. The gateway asks the broker for the account's state and its price, and compares that price with our own source.
3. The risk authority measures the order against the limits and signs, or refuses with a reason.
4. The page shows the person exactly what would be sent. Their confirmation carries a fingerprint of it.
5. The gateway checks everything again, stores the order, and makes a permit for exactly this order.
6. The broker connection uses up the permit and sends the order once.
7. What the broker answers is stored as an event of the order and compared with later answers.

If a step cannot be answered, the way ends there. See [LIVE_EXECUTION_POLICY.md](LIVE_EXECUTION_POLICY.md).
