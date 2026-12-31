# Strategies and the standard for testing them

A back-test says what a rule would have done on past prices. It does not say what it will do next. This page is the
standard every strategy here has to meet, from the first idea to the first order with real money.

## The way of a strategy

| Stage | What it means | Who decides |
|---|---|---|
| Draft | The rule and its settings are saved. A change makes a new version, and old versions never change. | You |
| Tested | A stored back-test belongs to it. | You, with the test's number |
| Paper trial | It is followed on prices that did not exist when the trial began. | You start it |
| Ready | It passed the trial. A real-money order for that instrument may name it. | Only the program |
| Retired | It is no longer used. Its record stays. | You |

Nobody can set "Ready" by hand, neither a person nor an agent nor an AI model.

### The paper trial

- Settings and assumptions are fixed at the start. Only bars that open after the start count.
- It is followed every hour and has to run for at least **90 days** and **20 finished trades**.
- The result is decided once, on the first bar at which both are reached. Waiting for a better number is not possible.
- It passes when it made money after charges, its deepest fall stayed within 1.5 times the back-test's own (never less
  than 5%, never more than 30%), its average trade is not clearly worse than in the back-test, and at most one trade in
  ten changed afterwards because the source corrected its prices.
- It goes on after it was passed. A fall beyond the limit takes the place away again.
- A trial that could not be followed for seven days does not count as ready until it is followed again.
- A new version of the strategy's own code ends its trials, because they tested something else.

An order with real money that names a strategy is refused without a passed trial (`STRATEGY_PROVEN` in the
[live execution policy](LIVE_EXECUTION_POLICY.md)). An order you decide yourself, without naming a strategy, does not
need one. Passing says that the rule did what the back-test promised for a few months. It does not promise a profit.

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

## Data kept for repeating a test

Each test stores its settings, its assumptions, the seed of every random step, the version of the strategy's code, and
the prices it used. "Repeat to confirm" calculates it again from those stored prices and says whether every number is
the same, and whether the source would give other prices today.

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

Holding a position over night costs money too. The test takes these yearly rates, and you can enter your own:

| Market | Borrowed money and short positions |
|---|---|
| Indian shares | 14.6% a year on borrowed money ([Zerodha](https://support.zerodha.com/category/trading-and-markets/margins/margin-leverage-and-product-and-order-types/articles/interest-calculation-for-mtf), 0.04% a day) |
| US shares | 6.75% on borrowed money ([Alpaca](https://docs.alpaca.markets/us/docs/margin-and-short-selling)), and 1% for a short position, which is an assumption |
| Currency pairs | 1% on the whole position, more for CZK, HUF, SAR, THB, ZAR (2%), and TRY (4%), an assumption close to [OANDA](https://www.oanda.com/us-en/trading/financing-fees/)'s own charge. The difference between the two interest rates is not included |
| Crypto | 0.02% every four hours, 43.8% a year (Kraken) |
| Futures | None, because the contract's price already holds it |
| Others | 10% on borrowed money and 3% for a short position, an assumption |

These were read on 30 December 2026. Indian rates for single trades are the ones Zerodha published, read on 28 December 2026. Check your own broker's before relying on
them. Where history has no bid and ask, the spread is the instrument's usual one, one tick, or 0.02% of the price,
whichever is largest.

## How a result is judged

The data are cut into parts in the order of time, and no part is used for two purposes.

| Part | Share | Used for |
|---|---|---|
| Training | about half | Searching for settings |
| Validation | about a fifth | The five best of the search are tried again here. The one whose weaker result is the best wins |
| Unseen | the last 30% | Judging only the winner |

With little data there is no validation part, and the result says so. Walk-forward repeats the search over and over on
older data and tests each choice on the period after it.

| Check | Passes when |
|---|---|
| `real_data` | Prices came from a real source. Simulated prices give no verdict at all. |
| `no_look_ahead` | Signals do not change when later bars are removed. |
| `profit_on_unseen_data` | It made money after costs. |
| `enough_trades` | At least 30 trades on the unseen data. |
| `unlikely_to_be_luck` | At least 95% probability that the result is better than zero (deflated Sharpe ratio), also after allowing for every other setting judged on the same bars before. |
| `unseen_data_is_fresh` | Fewer than five other settings were judged on these bars. After that they are no longer unseen. |
| `validation_agrees` | The winner also made money on the part between the search and the unseen data. |
| `walk_forward` | Most later periods made money. |
| `tuning_carries_over` | Less than a 50% chance that the tuning picked noise. |
| `better_than_random_timing` | Random entries rarely did as well. |
| `survives_double_costs` | Still profitable with twice the costs. |
| `other_settings_work` | Nearby settings also make money. |
| `better_than_holding` | Better return for its risk than buying and holding. |

The verdict is **none**, **weak**, or **some**, never more. "Some" justifies a paper trial, not confidence.

Each result also shows: return for the risk, the deepest fall and how long it lasted, the loss of a bad bar (1 in 20),
the average of those, the worst 20 bars in a row, the result in each market state, the result with higher charges, and
a map of two settings together. A broad good area on that map is a good sign. One good spot among bad ones is luck.

## Traps, and what stops them

| Trap | What stops it |
|---|---|
| Using the future | Only closed bars, orders at the next open, and a test that removes later bars and compares every signal |
| Tuning until it fits | Three parts, walk-forward, the probability of over-tuning, the map of settings |
| Trying again and again on the same unseen data | Every look is stored, counted, and makes the check for luck stricter |
| Only companies that survived | Each result says it. Delisted shares are not in the data, so results for a group chosen today look better than they should |
| Fills nobody would get | Half the spread, slippage, market impact, and a limit on the share of the daily volume. A gap through a stop fills at the open. If a bar holds both stop and target, the stop came first |
| Forgetting charges | Each market's charges, overnight costs, and a second run with twice the costs |
| A lucky moment to stop | The paper trial is decided once, at a bar nobody can choose |

## Methods

Chosen by whether they help and whether the data support them, not by how new they are.

| Method | Where | Remark |
|---|---|---|
| Technical and price-action rules, several bar sizes | `services/research/strategies.py`, division B of the agents | 15 strategies and your own rules |
| Changing volatility (GARCH, EWMA, range-based) | `services/quantitative/volatility.py` | Used for price ranges, which are checked against what came later |
| Kalman filter, Bayesian estimates | `services/quantitative/statistics.py`, `services/quantitative/forecasting.py` | Always with their uncertainty |
| Market states (hidden Markov model) | `services/quantitative/regimes.py` | Used for the breakdown by market state |
| Pairs and cointegration | `services/quantitative/statistics.py`, `services/research/portfolio_lab.py` | |
| Simulation and scenarios | `services/risk`, division D of the agents | |
| Portfolio weights | `services/research/portfolio_lab.py` | Seven methods, compared with equal weights |
| Gradient boosting and simpler models | `services/quantitative/ml.py` | Has to beat a coin and the last value on later data. On Reliance, TCS, and Bitcoin it did not |
| Company figures, news, screenshots | `services/research/fundamentals.py`, `services/news`, `services/vision` | |
| Deep learning, reinforcement learning | Not included | Nothing measured here justifies their cost. The simpler models found no edge |

## Other studies

- `POST /api/v1/strategies/compare` runs every strategy on the same bars and costs.
- `POST /api/v1/research/portfolio-backtest` tests equal weight, inverse volatility, minimum variance, risk parity,
  hierarchical risk parity, maximum Sharpe, and momentum rotation.
- `POST /api/v1/research/pair-backtest` tests trading the spread between two instruments. Indian shares cannot be sold
  short overnight in the cash market, so most pairs cannot be traded that way.
- Results are stored with the data and settings used (`/api/v1/research/experiments`), so they can be repeated.
- `POST /api/v1/strategies/versions/{version_id}/trial` starts a paper trial, and `GET /api/v1/strategies/trials` lists
  them.
