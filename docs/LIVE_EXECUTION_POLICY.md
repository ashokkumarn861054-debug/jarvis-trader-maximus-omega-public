# Live execution policy

How an order can reach a broker, who decides, and what happens when something goes wrong. The code is in
`services/execution/gateway/`. The brokers themselves are described in [BROKERS.md](BROKERS.md), and the limits in
[RISK.md](RISK.md).

**State of proof.** Every path below is tested against a pretend broker and against message shapes copied from the
brokers' documentation. No order has ever been sent to a real broker, a practice account, or a sandbox with this
application, because that needs an account of your own. Start with the smallest order your broker accepts.

## Four kinds of money

| Mode | Money | Orders |
|---|---|---|
| Paper | Made up, on this computer | On from the start |
| Practice | A broker's own test system | After you connect a practice account, one confirmation each |
| Real, read only | Real | Blocked. Holdings and orders can be read |
| Real, orders on | Real | Allowed for a limited time, one confirmation each |

A new installation has paper only. A real account always starts read only. An upgrade, a restart, a new key, or a new
sign-in never turns real orders on, and each of them ends a permission that was on. The mode is taken from what the
broker's own system answers, not from what someone typed.

## What has to be true before the first real order

1. The operator of the server set `APEX_LIVE_TRADING_ENABLED=true`. It is off by default. It places no order by itself.
2. A real broker account is connected and its broker confirmed the account.
3. The rules on file allow the route for a resident of the account's country. An unclear rule counts as "no".
4. Holdings and open orders agree with the broker's record.
5. An authenticator app is set up as the second step.
6. The owner gave a permission: password, code from the app, and the typed words `TRADE REAL MONEY`.
7. No emergency stop is on.
8. The audit log is intact.

The Brokers page shows all eight with their current state, and `GET /api/v1/live/readiness` returns them.

### The permission

It belongs to one account and names the largest order, the total value, the number of orders, the instruments, the
sides, and the end. It never lasts longer than 12 hours, covers at most 50 orders and 20 instruments, and cannot go
above the operator's own limits (`APEX_LIVE_MAX_ORDER_VALUE`, `APEX_LIVE_MAX_DAY_VALUE`). It ends at its time, when
the owner ends it, and at sign-out, a password change, a new broker sign-in, or a restart of the program.

## The way of one order

1. **Draft.** A person, the assistant, or a spoken request prepares it. Nothing leaves the computer. Drafts from the
   assistant or from speech are marked as such, and they pass the same checks.
2. **Checks.** All of them run, and each gives its result in words. One that cannot be answered counts as failed.
3. **Confirmation.** The page shows broker, account, side, instrument, quantity, order type, price, value, loss at the
   stop, charges, and money needed. A person presses the button within five minutes. For real money there is also a
   box to tick. The confirmation carries a digest of exactly what was shown, so a changed order needs a new one. A
   voice, an API key, an agent, and the Claude app connection cannot confirm.
4. **Checks again**, with fresh prices and fresh account data.
5. **Sent once**, with our own reference. The broker connection needs a signed permit for exactly this order. The
   permit works once and for 15 seconds. The order is stored before it is sent.
6. **Followed** every 15 seconds until it is filled, cancelled, rejected, or expired.

A market order is sent as a limit order close to the price that was shown, so it cannot fill far away from it.

## The checks

Each has a stable code, which the interface returns and the audit log keeps.

| Question | Codes |
|---|---|
| **A. Who, and which account?** | `ACCOUNT_CONNECTED`, `MODE_VERIFIED`, `ACCOUNT_ACTIVE`, `MODE_ALLOWS_ORDERS`, `ROUTE_ELIGIBLE`, `AUTHORIZATION_BOUNDS`, `STRATEGY_PROVEN` |
| **B. Is this exactly the order that was meant?** | `INSTRUMENT_MAPPED`, `ORDER_TYPE_SUPPORTED`, `QUANTITY_VALID`, `PRICE_ON_TICK`, `SESSION_OPEN`, `PRICE_FRESH`, `PRICE_ENTITLED`, `PRICE_COLLAR`, `CIRCUIT_LIMITS`, `PRICE_AGREES`, `NOT_A_DUPLICATE`, `HOLDINGS_COVER_SALE` |
| **C. Is it within the limits?** | `RISK_…`, one for each control of the independent risk authority, `RISK_CAN_BE_MEASURED`, `ENOUGH_MONEY`, `ONLY_REDUCES` |
| **D. Is the account's state known?** | `EMERGENCY_STOP`, `NOTHING_UNRESOLVED`, `RECORDS_AGREE` |

`STRATEGY_PROVEN` concerns orders with real money that name a strategy. Such a strategy needs a finished paper trial on
that instrument: at least 90 days and 20 trades on prices that did not exist when it began
([the standard](STRATEGIES.md#the-paper-trial)). An order that only makes a position smaller does not need it.

Some numbers: a price older than 60 seconds is refused. A second source that differs by more than 1.5% stops the
order. An order may reach at most 0.5% past the current price for shares (0.1% for currencies), and a waiting order may
be at most 20% away (5% for currencies). An order that only makes a position smaller skips the limits that would keep
someone in a loss, never the checks of identity and integrity.

## When the answer is missing

If the connection breaks after an order was sent, nobody knows whether the broker has it. The order becomes
"uncertain" and **is never sent again by itself**.

- The application looks for it at the broker by our reference, again and again.
- Until there is an answer, no other order can leave for that account.
- If the broker's interface cannot tell, the owner looks at the broker's own website and records what it shows. The
  audit log keeps that answer and who gave it.

After a restart, every order that was on its way is treated the same way.

## Records that do not agree

Holdings, orders, fills, and money are compared with the broker's record every 15 seconds while an order is open, and
every five minutes otherwise, as long as the account is signed in. A difference blocks new orders and raises an alert.
It is never corrected silently.

- An order placed elsewhere, such as in the broker's own app, counts once it fills and shows as a difference.
- So do deposits of shares, splits, and bonus issues.
- The owner reads the difference on the account's page and accepts it. The accepted state is the new starting point.

## Emergency stop

There are four: everyone on the server (administrators only), all accounts of one person, one account, and one
strategy. The red button at the top of every page stops all of a person's accounts, paper included.

- New orders that would add risk are blocked at once.
- Orders at a broker that have not filled and would add risk are cancelled. Each cancellation is checked, and one that
  the broker does not confirm is reported.
- Orders that only make a position smaller, such as a stop-loss, stay.
- Positions stay open. **The application never sells anything by itself.** Closing by hand stays possible.
- Turning a stop off needs the password, and the code from the app if one is set up.

## What an AI may do

The assistant, the 130 agents, the research models, and AI apps connected through [MCP](MCP.md) have no way to a
broker. They read an account summary without names, numbers, or keys. The assistant can prepare a draft, and a person
decides. A test walks through the program's imports and fails if an agent or a strategy could reach a broker
connection.

## Keys and sign-in

- Broker passwords and PINs are never asked for. Upstox and Zerodha are opened in the browser, and the account is
  connected with the token that they hand back.
- Keys and tokens are encrypted in the database (AES-256-GCM) and never returned, logged, or shown.
- The address that a broker sends the browser back to contains a one-time answer. The page removes it from the address
  bar at once. If you start the server with plain `uvicorn`, add `--no-access-log`, because uvicorn would write that
  address to its log. `python -m apps.api` and the start file do not write it.
- Lost the authenticator? The operator runs `python -m scripts.manage_users clear-authenticator EMAIL`. This ends every
  permission for real orders.

## Rules for residents of India

Read on 29 December 2026. This is a summary by a program, not legal advice. Rules change, so look at the sources.

| Route | In this application | Why |
|---|---|---|
| Shares on NSE and BSE through Upstox or Zerodha | Allowed | Both are registered with SEBI. Since 1 April 2026 they accept orders through an interface only from a registered static internet address, and more than ten orders a second need a registered strategy ([SEBI](https://www.sebi.gov.in/sebi_data/attachdocs/sep-2025/1759232056254.pdf), [Zerodha](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip), [Upstox](https://community.upstox.com/t/important-new-sebi-exchange-mandates-for-api-trading-effective-1st-april-2026/14822)) |
| United States shares through Alpaca | Reading only, real orders blocked | The Liberalised Remittance Scheme allows investments abroad within limits. Whether orders through this interface fit it needs a qualified person |
| Currencies through OANDA | Practice only | Residents may trade currencies only with authorised persons and on authorised platforms (RBI, FEMA) |
| Everything else | Blocked | No adapter, or not assessed |

Other countries are blocked for real money until someone adds and reviews their rules in
`services/markets/compliance.py`.
