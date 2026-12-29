# Architecture

One Python application, one database, and a web page it serves itself. It runs on one computer or in one container.

```
 browser (apps/web, no framework)          programs with an API key
          \                                        /
           FastAPI  (apps/api): sign-in, permissions, rate limits, security headers
           |
   +-------+---------+-------------+-------------+---------------+
   |                 |             |             |               |
 market data      paper account  strategy lab  130 agents    screenshots, news,
 (services/        (services/    (services/    + supervisor  alerts, accounts
  market_data)      execution)    research)    (services/
   |                 |                          agents)
   |            risk authority                   |
   |            (services/risk)            AI gateway (optional)
   |                 |                    (services/ai_gateway)
   +---------- database (SQLite or PostgreSQL) and encrypted files ----------+

 background worker (apps/worker, or inside the web server): fills waiting orders and stops,
 checks alerts, scores forecasts, checks the audit chain, deletes expired data
```

## Folders

| Folder | What it holds |
|---|---|
| `apps/api` | The web server, the routes, and the container that wires the services together. |
| `apps/web` | The workstation: plain HTML, CSS, and JavaScript modules, under a strict content security policy. |
| `apps/worker` | The background jobs as their own process. |
| `apps/mcp` | The connection for Claude and other AI apps. It is a client of the API with a key of its own ([MCP.md](MCP.md)). |
| `core` | Settings, shared types, money arithmetic, cryptography, guards, logging, and metrics. |
| `services` | One folder per area: market data, markets and calendars, quantitative methods, research, risk, execution, agents, AI gateway, news, OCR, vision, monitoring, accounts, jobs. |
| `adapters` | The OANDA practice adapter. |
| `infrastructure` | Database models and migrations, the Dockerfile, the Compose file, and the Render blueprint. |

## Rules the design keeps

- **A price is never made up.** If no source can answer, the request fails and says what each source said. Simulated
  prices exist only when switched on and are labelled on every value.
- **The risk authority decides every new position** and signs its approval. The venue refuses an order without one.
  It imports nothing from agents, strategies, or models.
- **Agents read and suggest; they cannot act.** Their permissions include previewing an order, never placing one, and
  each needs the matching permission of the person asking.
- **Model output is checked** before anyone sees it: numbers must come from the evidence.
- **Every change of consequence is recorded** in a hash-chained, signed audit log.

## One paper order, start to finish

1. `POST /api/v1/demo/orders` with an idempotency key. The caller needs the `demo` permission.
2. The paper engine gets a current quote and the account's state.
3. The risk authority runs its checks ([RISK.md](RISK.md)) and returns a signed decision.
4. The venue verifies the signature, applies spread, slippage, impact, and charges, and records the fill.
5. The ledger, the position, and the audit log change in one transaction.

## One question, start to finish

1. `POST /api/v1/assistant/ask`. The supervisor works out the task and instrument (rules, or a model if set up).
2. The chosen agents run in a thread pool with time limits; one that fails or lacks data says so.
3. The supervisor combines their views, counts disagreement, and may preview (not place) a paper order.
4. If a model wrote the text, it is checked against the evidence. The answer and every agent run are stored.

## Scale

The server is a single process by design. Rate limits and sign-in lockouts are counted per process, and a price feed
or worker job takes a database lease so two processes do not do it twice. With PostgreSQL, several web processes can
share the data; SQLite suits one person on one machine. Measured speed is in [READINESS.md](READINESS.md).
