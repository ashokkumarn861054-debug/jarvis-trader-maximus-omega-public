# Brokers

**No order from this application reaches any broker or market.** Trading happens only in the built-in paper account,
which fills orders from the prices the application has, with modelled spread, slippage, impact, and charges.

## OANDA practice adapter (not connected)

`adapters/brokers/oanda_sandbox.py` can read a practice account and send a market order with a stop-loss.

- It refuses any host other than `api-fxpractice.oanda.com`, so it cannot be pointed at a real-money account.
- An order needs the risk authority's signed approval, exactly like a paper order.
- A failed send is never repeated, because the first may have filled. `find_order` looks it up by our own id.

It is **not wired into any route or screen**, and it has only been tested against recorded message shapes, never a
real practice account, because the project has no OANDA account or token. `JARVIS_BROKER_*` settings only change what
the system page reports.

To finish it you would need: an OANDA practice account and token (where OANDA is allowed for you; Indian residents
may only trade currency through RBI-authorised platforms), a route that sends approved orders to it, reconciliation of
its fills with the ledger, and a run of the tests against the real practice host.

## Indian brokers

None is connected. Placing orders through a broker's API in India falls under SEBI's rules for API and algorithmic
trading, and each broker has its own terms. An adapter would need your broker account, your approval, and testing in
the broker's sandbox before anything else.

## Before real money

`GET /api/v1/live/readiness` lists the conditions. The first one, a reviewed adapter for a regulated broker, is not met
by this build and cannot be switched on by configuration.
