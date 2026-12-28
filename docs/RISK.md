# Risk rules

Every new paper position passes through one risk authority (`services/risk/authority.py`). It has no access to
agents, strategies, models, or the network. It gets facts, applies the limits, and returns a decision signed over the
exact order. The paper venue refuses an order without that signature, so nothing can open a position by calling the
venue directly. A missing, non-finite, or stale input is a reason to refuse, never to skip a check.

## Limits

The operator sets the platform limits with `JARVIS_RISK_POLICY`. A person can only make their own limits stricter
(Portfolio page, or `PUT /api/v1/risk/limits`). No setting can go past the hard ceiling.

| Limit | Default | Hard ceiling |
|---|---|---|
| `max_risk_per_trade_pct` (loss if the stop is hit, share of equity) | 2% | 10% |
| `max_open_risk_pct` | 6% | 30% |
| `max_daily_loss_pct` | 5% | 25% |
| `max_total_drawdown_pct` (below the account's peak) | 10% | 50% |
| `max_order_value_multiple` (times equity) | 15 | |
| `max_gross_exposure_multiple` | 30 | 50 |
| `max_margin_use_pct` | 90% | 100% |
| `max_symbol_exposure_pct` | 30% | 100% |
| `max_sector_exposure_pct` | 60% | 100% |
| `max_total_exposure_lots` (currency pairs) | 5 | |
| `max_open_positions` | 10 | |
| `max_same_currency_positions` | 3 | |
| `max_orders_per_hour` | 20 | |
| `duplicate_window_seconds` | 3 | |
| `max_signal_age_seconds` | 300 | 86,400 |
| `max_spread_pct` | 2% | |
| `max_spread_multiple` (times the usual spread) | 10 | |
| `max_participation_pct` (share of average daily volume) | 5% | |
| `max_annual_volatility` | 250% | |
| `max_volatility_ratio` (now against usual) | 4 | |
| `max_price_jump_pct` / `max_price_jump_sigmas` | 20% / 10 | |

## Checks on every order

Inputs and state: `valid_numbers`, `valid_quote`, `emergency_stop`, `venue_connection`, `reconciliation`,
`account_value`, `equity`. Losses: `daily_loss`, `drawdown`. The instrument and order: `instrument_permitted`,
`quantity`, `short_selling`, `order_type`, `stop_loss` (every order needs one), `take_profit`, `signal_age`,
`order_rate`, `duplicate_order`. The market: `fresh_data`, `liquidity_spread`, `abnormal_price`,
`liquidity_volume`, `volatility`, `volatility_spike`, `reference_history`, `data_consistency` (simulated and real
positions are never mixed). Size: `risk_per_trade`, `total_open_risk`, `open_positions`, `order_value`,
`portfolio_exposure`, `margin`, `concentration`, `sector_concentration`, `currency_lots`, `currency_concentration`.

`POST /api/v1/demo/orders/preview` runs all of them without placing anything and returns each result with its figures.

## Emergency stop

`POST /api/v1/demo/emergency-stop` with `{"active": true}` blocks new positions for your account at once, cancels
waiting orders, and records it in the audit log. Closing positions stays possible. `{"active": false}` lifts it.

## Real money

There is no code that sends an order to a market. `JARVIS_LIVE_TRADING_ENABLED` stops the server from starting,
`Settings.live_trading_enabled` can only be `False`, and `GET /api/v1/live/readiness` lists what would have to exist
first. See [BROKERS.md](BROKERS.md).

## What the risk layer cannot do

Stops are checked against prices the application sees. A gap can jump over a stop, so a loss can be larger than
planned. The worker checks open orders every 15 seconds by default.
