# Risk rules

Every order passes through one risk authority (`services/risk/authority.py`), on paper and at a broker alike. It has no
access to agents, strategies, models, or the network. It gets facts, applies the limits, and returns a decision signed
over the exact order. The paper venue and the order gateway refuse an order without that signature, so nothing can open
a position by calling them directly. A missing, non-finite, or stale input is a reason to refuse, never to skip a check.

## Limits

The operator sets the platform limits with `APEX_RISK_POLICY`. A person can only make their own limits stricter than
those (Risk center, or `PUT /api/v1/risk/limits`). Making an own limit looser again needs the password, and the code
from the authenticator app if one is set up. Every change is kept with its time, reason, and proof, and the Risk center
shows the earlier versions. No setting can go past the hard ceiling, and no agent, strategy, or API key can change one.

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
| `max_country_exposure_pct` (one country other than the account's own) | 40% | 100% |
| `max_foreign_currency_pct` (everything priced in another currency) | 60% | 100% |
| `max_correlated_exposure_pct` (holdings that moved together with this one) | 60% | 100% |
| `correlation_threshold` (what counts as moving together) | 0.7 | 1 |
| `max_gap_loss_pct` (one very bad day, or a gap past every stop) | 25% | 50% |
| `max_broker_share_pct` (share of the money in broker accounts at one broker) | 100% | 100% |
| `max_total_exposure_lots` (currency pairs) | 5 | |
| `max_open_positions` | 10 | |
| `max_same_currency_positions` | 3 | |
| `max_orders_per_hour` | 20 | |
| `max_orders_per_day` | 60 | |
| `max_strategy_orders_per_hour` | 10 | |
| `max_losing_streak` (losing trades in a row on one day) | 5 | |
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
`account_value`, `equity`. Losses: `daily_loss`, `drawdown`, `losing_streak`. The instrument and order: `instrument_permitted`,
`quantity`, `short_selling`, `order_type`, `stop_loss` (every order needs one), `take_profit`, `signal_age`,
`order_rate`, `daily_order_count`, `strategy_order_rate`, `duplicate_order`. The market: `fresh_data`, `liquidity_spread`, `abnormal_price`,
`liquidity_volume`, `volatility`, `volatility_spike`, `reference_history`, `data_consistency` (simulated and real
positions are never mixed). Size: `risk_per_trade`, `total_open_risk`, `open_positions`, `order_value`,
`portfolio_exposure`, `margin`, `concentration`, `sector_concentration`, `country_concentration`, `foreign_currency`,
`correlated_exposure`, `gap_loss`, `currency_lots`, `currency_concentration`. At a broker also `broker_concentration`.

`POST /api/v1/demo/orders/preview` runs all of them without placing anything and returns each result with its figures.

## Emergency stop

The red button at the top of every page, or `POST /api/v1/emergency-stops`, blocks new positions in all of your accounts
at once: paper, practice, and real. It cancels waiting orders and is recorded in the audit log. Closing positions stays
possible, and nothing is ever sold automatically. Turning it off needs your password. There are also stops for one
account and one strategy, and an administrator can stop everyone on the server.

## Real money

Real orders pass the same limits and more checks. They are off until the operator and the owner of the account have both
allowed them. See [LIVE_EXECUTION_POLICY.md](LIVE_EXECUTION_POLICY.md).

## What the risk layer cannot do

Stops are checked against prices the application sees. A gap can jump over a stop, so a loss can be larger than
planned. The worker checks open orders every 15 seconds by default.
