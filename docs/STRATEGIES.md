# Strategies and back-testing

A back-test says what a rule would have done on past prices. It does not say what it will do next.

## Strategies

| Id | Idea it tests | Family |
|---|---|---|
| `ema_crossover` | Prices that have started to move keep moving long enough to pay for the false starts. | trend following |
| `supertrend_follow` | A trend is intact until price gives back a set number of average ranges. | trend following |
| `time_series_momentum` | A market that rose over the past months is more likely to rise over the next one. | momentum |
| `macd_momentum` | Acceleration in the direction of the longer trend continues for a while. | momentum |
| `rsi_mean_reversion` | Short, fast moves partly reverse because they were driven by impatient orders. | mean reversion |
| `bollinger_reversion` | In a sideways market, price returns to its average after an unusual distance from it. | mean reversion |
| `breakout_atr` | A close beyond the recent range shows that one side has run out of orders. | breakout |
| `squeeze_breakout` | Unusually quiet periods end in larger moves. | breakout |
| `volume_breakout` | A new high matters more when many shares changed hands on the way. | breakout |
| `scalping_reversion` | Very short price spikes are partly noise from the spread and single large orders. | scalping |
| `opening_range_breakout` | The first minutes collect overnight news, and leaving their range shows which side won. | intraday |
| `vwap_reversion` | Large orders are benchmarked to the day's average price, which pulls price back towards it. | intraday |
| `swing_pullback` | Short dips inside a rising market are bought by those who missed the move. | swing |
| `position_trend` | Holding only above the long average avoids part of the deepest falls. | position |
| `custom_rule` | Your own entry and exit rules. Write the reason down before testing it. | custom |

`GET /api/v1/strategies` returns each one with its settings, allowed ranges, limits, and the market conditions it was
designed for.

## How a back-test trades

1. What the strategy wanted at the last close is done at the next bar's open, at a price made worse by half the
   spread, slippage, and market impact.
2. Stops and targets are checked inside the bar, starting with the bar of entry. A gap through a stop fills at the
   open. If one bar contains both the stop and the target, the stop is assumed to have come first.
3. Day-trading strategies are closed at the last bar of the session.
4. The account is valued at each close, including the open position.

The paper account uses the same fill, cost, and slippage code, so the two can be compared.

## Costs

| Market | Assumed charges |
|---|---|
| Indian shares, delivery | No brokerage; securities transaction tax 0.1% each side; exchange, SEBI, stamp, GST, and depository fees |
| Indian shares, same day | Brokerage 0.03% up to Rs 20 an order; transaction tax 0.025% on sales; the other fees |
| Foreign exchange | USD 3.50 per lot each side |
| US shares | No commission (small regulatory fees on sales are not included) |
| Crypto | 0.10% each side |
| Other shares | 0.10% each side |
| Futures | 2.50 per contract each side |

Indian rates are the ones Zerodha published, read on 28 December 2026. Check your own broker's before relying on
them. Where history has no bid and ask, the spread is the instrument's usual one, one tick, or 0.02% of the price,
whichever is largest.

## How a result is judged

The lab keeps part of the data unseen, tunes only on the rest, and then answers these questions about the unseen part.

| Check | Passes when |
|---|---|
| `real_data` | Prices came from a real source. Simulated prices give no verdict at all. |
| `no_look_ahead` | Signals do not change when later bars are removed. |
| `profit_on_unseen_data` | It made money after costs. |
| `enough_trades` | At least 30 trades on the unseen data. |
| `unlikely_to_be_luck` | At least 95% probability that the result is better than zero (deflated Sharpe ratio). |
| `walk_forward` | Most later periods made money. |
| `tuning_carries_over` | Less than a 50% chance that the tuning picked noise. |
| `better_than_random_timing` | Random entries rarely did as well. |
| `survives_double_costs` | Still profitable with twice the costs. |
| `other_settings_work` | Nearby settings also make money. |
| `better_than_holding` | Better return for its risk than buying and holding. |

The verdict is **none**, **weak**, or **some**, never more. "Some" justifies paper trading, not confidence.

## Other studies

- `POST /api/v1/strategies/compare` runs every strategy on the same bars and costs.
- `POST /api/v1/research/portfolio-backtest` tests equal weight, inverse volatility, minimum variance, risk parity,
  hierarchical risk parity, maximum Sharpe, and momentum rotation.
- `POST /api/v1/research/pair-backtest` tests trading the spread between two instruments. Indian shares cannot be sold
  short overnight in the cash market, so most pairs cannot be traded that way.
- Results are stored with the data and settings used (`/api/v1/research/experiments`), so they can be repeated. A
  strategy version moves through `draft`, `tested`, `paper`, `retired` only with a note of the evidence.
