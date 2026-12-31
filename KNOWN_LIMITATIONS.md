# Known limitations

What this application does not do, does only roughly, or has not been checked. Read this before you rely on a number.

## The largest

- **No broker connection has ever been used with a real account, a practice account, or a sandbox.** The adapters for
  Upstox, Zerodha, Alpaca, and OANDA were tested with message shapes copied from the brokers' documentation. The first
  real order you confirm is also the first real test, so make it the smallest one your broker accepts.
- No forecast here is certain, and a good back-test is not a promise about the future.
- The price sources have been used for days, not weeks: Binance, Kraken, Coinbase, and the European Central Bank's
  rates on 29 and 30 December 2026, and Upstox from 28 to 30 December. Twelve Data and Alpha Vantage were called only
  with their public demo keys. `python scripts/check_sources.py` asks them all again.
- No AI model has been called for real. No key or local model was available, so the model adapters have been tested
  only against stand-ins. Everything works without a model.
- News comes from eight official feeds (central banks, SEBI, and the US Bureau of Economic Analysis). There is no feed
  of a newspaper or a news agency, because those need a contract. News and dividends of Indian companies need your own
  real Upstox account, and that part was written from Upstox's documentation and has never met a real account.
- NSE and BSE notices and the labor statistics of the US are not read, because their sites do not allow a program to
  collect them. The dates of the US figures are in the calendar.
- The calendar of official dates was made by hand for 2027. The Reserve Bank has published its dates only up to 5
  February 2027, and the day of the Union Budget is not official yet. The News page shows where each list ends.
- Nothing has been deployed to a server on the internet, so nothing here has been proven to run around the clock.
- Voice was never tried with a person's voice, and the desktop companion was never seen on a person's desktop. GitHub
  draws and measures it on Windows Server, and written sentences stand in for speech.

## Money and paper trading

- A position in an instrument priced in another currency is treated as financed in that currency. Its profit and
  loss moves with the exchange rate, and the money paid for it does not.
- Dividends, interest, overnight financing, and borrowing fees are not applied to paper positions.
- Share splits and bonus issues are not applied for you. A price jump of 35% or more pauses the automatic stop and
  asks you to adjust the position. A smaller one, such as a 1-for-4 bonus, is not noticed and can set off a
  stop-loss.
- An Indian share bought and sold on the same day is charged as a delivery trade, not an intraday trade.
- Trading charges for foreign exchange, US shares, crypto, and futures outside India are assumptions, not a
  broker's price list.
  Indian charges follow Zerodha's published list as read on 28 December 2026 and change with budgets and circulars.
- The highest account value, which the drawdown limit is measured from, is recorded when the account is revalued, so
  a peak between two checks is missed.
- Just after a trade, stops and targets are checked against live prices only, until the next full bar.
- An order filled inside a bar is stamped with the time the bar started.
- The orders-per-hour limit does not count rejected orders.
- Paper orders created by an earlier release are labeled simulated, because that release used made-up prices.

## Market data

- Free data plans are limited, and most are for personal use only. NSE's terms do not allow automated collection, so
  its files can only be imported by hand. Upstox data is for private use: with it switched on, registration closes
  after the first account.
- From midnight until about 4 AM in India, Upstox may answer with the close of the day before. A newer close is used if
  this program has already stored it; otherwise the price is marked "Cached" with its date.
- Indian exchange holidays are loaded for 2026 and 2027 only, so gaps in the prices of earlier years are not looked
  for. Holidays for London, Tokyo, Hong Kong, Frankfurt, foreign exchange, and futures are not loaded.
- There is no option price history, so option strategies cannot be back-tested. A future has only the two to three
  months of its own contract, which is enough for bars of up to an hour and too short for days. Earlier contracts are
  not joined to it.
- Binance prices coins in USDT, which is close to a dollar but not the same. When tried, its daily closes differed
  from Kraken's dollar closes by about 0.1%.
- The European Central Bank gives one rate a day, without a high, a low, or a volume. Agents that need those say so.
- Price history is used as the source provides it. Where a source does not adjust for splits, a split looks like a
  price move in charts and back-tests.

## Research and back-tests

- A back-test runs in the instrument's own currency and charges no borrowing fees or dividends.
- The instruments were chosen today, so companies that failed are missing and results look better than they were.
- History has no buy and sell quotes, so the spread is assumed.
- Pairs trading needs short selling, which Indian cash shares do not allow overnight.
- A test for a pattern is sometimes wrong. On prices made by pure chance, the pairs agent still sees a pattern in
  about 17 of 100 cases, and each of the others in fewer than 9. A pattern that was found is a reason to look closer,
  not proof.
- Deep-learning and sequence models need thousands of bars before they have anything to learn from.
- The names given to market conditions (trending, ranging, risk-on, and so on) use fixed cut-offs, which are
  conventions and not fitted values. Risk-on and risk-off are judged only by the global market monitoring agent.
- Stress cases are illustrations, not predictions. Option prices use the Black-Scholes model, which is for options
  that can be exercised only at expiry.

## Agents, models, and reading pictures

- The assistant knows everyday names, such as "bitcoin" or "Reliance", only for the instruments listed in the
  application. For another Indian share, write its exchange symbol, such as `ABC.NS`.
- News tone comes from a word list, which misses irony and context.
- A picture of a chart is read only if its candles are green and red. Pictures from other programs were not tried, only
  drawn charts that imitate them and this program's own. Where lines have the color of the candles, some candles are
  "not clear", and in compressed pictures about 1 in 100 real ones is wrongly called different
  ([figures](docs/VERIFICATION_REPORT.md#reading-chart-pictures)). Use a screenshot: in a photo of a screen, tilt, grain,
  and perspective hide what matters. It never gives a direction.
- An agent that runs out of time is reported as timed out, but its calculation stops only when it next checks.

## Broker accounts

- Upstox and Zerodha accept orders through their interfaces only from a static internet address that you register with
  them (a SEBI rule since 1 April 2026). Most home connections have a changing address.
- Upstox and Zerodha end every sign-in in the early morning, so you sign in again each day.
- Neither can attach a stop-loss to an order. The application prepares it as a second order after the fill. Until you
  confirm that one, nothing limits the loss.
- Shares only at Upstox, Zerodha, and Alpaca, and currency pairs only at OANDA. No futures or options.
- Real orders for United States shares are blocked for residents of India until someone qualified has confirmed the
  route. Other countries of residence are blocked altogether.
- Prices and order states are asked for every 15 seconds. The brokers' live streams are not used.
- An order placed in the broker's own app counts here once it fills, and shows as a difference that you accept.

## Accounts, security, and operations

- Email addresses are not verified, and there is no password reset by email. The server's owner can reset a password
  from the command line. An authenticator app protects real orders, looser limits, and turning off a stop, not the
  sign-in itself.
- Signing out clears the sign-in from that browser only. A token copied elsewhere keeps working until it expires
  (8 hours unless you change it) or you choose **Sign out everywhere** on the Settings page.
- Sign-in protection and request limits are counted in each server process. Running several copies multiplies the
  allowance.
- On a server for others, `APEX_ALLOWED_HOSTS` has to name it. Only a server on your own computer recognizes foreign
  names by itself.
- The daily copies of the database lie on the same disk. A broken disk takes them too, so copy one elsewhere now and
  then. PostgreSQL gets no daily copy from the application.
- The steps behind a reference are kept in memory and are gone after a restart. The audit log stays.
- The result of checking the audit log is reused for 30 seconds.
- Alerts appear inside the application only. Nothing is sent by email, text message, or push.
- One advisory for the Pillow image library (CVE-2026-137940) is skipped by the dependency check. It needs a
  crafted TIFF file and a function this application does not use. See [docs/SECURITY.md](docs/SECURITY.md).

## Speed

- A full assistant answer, which runs about fifteen agents, takes around 3 seconds on 4 CPUs with simulated prices.
- With real prices, the first question on a new installation takes up to 20 seconds, because price histories are
  downloaded. Later ones take 1 to 6 seconds, and up to 13 for "should I buy" or the first look at a new market.
- With 16 callers at once on simulated prices, the slowest 1% of requests take more than 2 seconds.
- On two processor cores a robustness check of a strategy or an answer of the assistant takes several seconds, and up to
  ten when three run at once. Prices stay quick meanwhile.

## Not tried

- macOS. GitHub could not provide a machine for it.
- A home Windows PC. GitHub installs, starts, and tests the application on Windows Server 2025. On Windows 11, Smart App
  Control may block it, because nothing in it is signed ([what to do](docs/INSTALLATION.md#if-windows-blocks-it)).
- The connection inside the Claude app itself. It was tested with the official MCP client and file checker.
- A real phone or tablet. The pages were checked in a browser set to a phone-sized screen.
- The container's text-recognition install step was run only by the automatic checks on GitHub.

The repository has no license file, so others have no stated right to use the code.
