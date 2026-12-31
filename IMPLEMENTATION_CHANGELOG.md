# Implementation changelog

Commits on the branch `claude/project-thread-dtl88x`, oldest first: the rebuild of 4.4.0, then
[version 5](#version-5). It started from commit `58c9559`. Times are UTC. The newest commits, including the one that
added this list, are in `git log`.

| Commit | Time | What changed |
|---|---|---|
| `3b35041` | 2026-12-28 13:21 | wip: real market data layer, instrument registry, calendars, and database migrations |
| `72b8f7b` | 2026-12-28 13:45 | wip: paper trading engine, signed risk approvals, real trading charges, database tests |
| `92dc0c9` | 2026-12-28 13:53 | wip: analytics library for indicators, volatility, statistics, regimes, tails, and forecasts |
| `5e8c53f` | 2026-12-28 14:10 | wip: machine learning and neural modules, analytics tested against reference libraries |
| `f380aa0` | 2026-12-28 14:17 | wip: alerts, live-trading gate, OANDA practice adapter, and input guards rebuilt with tests |
| `b07ffe3` | 2026-12-28 14:33 | wip: strategy lab with event-driven, vectorised, portfolio and pairs back-tests, validation checks, and portfolio risk analytics |
| `910f01d` | 2026-12-28 14:45 | wip: server rebuilt with roles, scopes, API keys, background worker, and new routes |
| `ec66cf8` | 2026-12-28 14:50 | wip: API tests, page styles, and page building blocks |
| `5a423c3` | 2026-12-28 15:07 | Web workstation: nine pages, sign-in, charts, order ticket, strategy lab, API reference, and a browser test |
| `07bf816` | 2026-12-28 15:08 | Simple start command, .env support, and pinned dependencies |
| `c50ad63` | 2026-12-28 15:17 | AI gateway: four providers, daily budget, fallback, recovery, and checked answers |
| `3218ca6` | 2026-12-28 19:07 | 129 specialist agents in ten divisions on one guarded framework |
| `ab86e86` | 2026-12-28 19:14 | Supervisor, agent runner, the agents' data door, and assistant routes |
| `a56d8c1` | 2026-12-28 19:28 | Test every agent, the runner, the supervisor, and the assistant routes |
| `a022169` | 2026-12-28 19:35 | Add the Agents and Assistant pages |
| `2d41d25` | 2026-12-28 19:36 | Fix a test assertion and two long lines |
| `9131929` | 2026-12-28 19:46 | Add news, chart screenshots, and the routes of earlier releases |
| `b723dac` | 2026-12-28 19:49 | Add the worker process, migration, account, and backup tools |
| `50c7184` | 2026-12-28 19:55 | Rebuild the container, compose, Render, and CI files |
| `3c53db6` | 2026-12-28 20:00 | Add order blocks and reward-to-risk back, and update the spread test |
| `3786a5d` | 2026-12-28 20:04 | Test every route and page call, widen the secret scan, and fix price labels |
| `1624604` | 2026-12-28 20:06 | Add journey, opening-hours, and outdated-price tests |
| `f585912` | 2026-12-28 20:10 | Move the earlier tests onto the new code and rewrite the helper scripts |
| `8f2e9be` | 2026-12-28 20:15 | Make format, type, and security checks pass |
| `9fd0cbe` | 2026-12-28 20:18 | Let the alembic command import the application |
| `6d2cd36` | 2026-12-28 20:26 | Add the agent registry and the API and database reference, written from the code |
| `324d00a` | 2026-12-28 20:29 | Handle weekend-dated daily bars, and ask Alpha Vantage only for what free keys give |
| `19e5696` | 2026-12-28 20:30 | Add the market and price-source reference, written from the code |
| `edf913e` | 2026-12-28 20:32 | Remove the news API key setting, which nothing reads |
| `87e495b` | 2026-12-28 20:36 | Write the guides for configuration, design, strategies, risk, models, brokers, and security |
| `5363cee` | 2026-12-28 20:44 | Judge risk-on and risk-off, and replace the old status reports with guides |
| `8eff460` | 2026-12-28 20:50 | Refuse out-of-range audit cursors and random seeds instead of crashing |
| `f501eb3` | 2026-12-29 00:13 | Show the Kalman trend and GARCH forecasts, and count the newest move in risk |
| `eab1af7` | 2026-12-29 00:31 | Add the requirements ledger, readiness page, and final report |
| `40a1fbb` | 2026-12-29 00:31 | Bring the implementation changelog up to date |
| `9979f99` | 2026-12-29 00:33 | Say "1 agent", not "1 agents", and print the application name once |
| `d9254a7` | 2026-12-29 00:35 | Label answers written by fixed rules as calculated, and show source names properly |
| `c4c31a4` | 2026-12-29 00:45 | Record the results from GitHub in the report and ledger |
| `8bff6f7` | 2026-12-29 00:54 | Wait for other processes when switching a new SQLite database to write-ahead logging |
| `ff7b986` | 2026-12-29 01:07 | Record the final results in the report and ledger |
| `97d89cc` | 2026-12-29 01:18 | Fit the watchlists on a phone, and explain how to open the page from one |
| `ec8c2ae` | 2026-12-29 02:29 | Show small quantities and cheap prices with every digit that counts |
| `8bed22e` | 2026-12-29 02:29 | Correct the crypto and currency sources after trying them for real |
| `ffa25af` | 2026-12-29 02:29 | Make the agents' answers right for coins and for currencies with one price a day |
| `3f40821` | 2026-12-29 02:43 | Stop agents from taking luck for a pattern, and say what was ever proven |
| `015c0f2` | 2026-12-29 05:08 | Let the assistant understand everyday names of instruments |
| `d9fb986` | 2026-12-29 05:13 | Fetch enough history for every coin, and plan the order that a question names |
| `f78565b` | 2026-12-29 05:23 | Suggest closing a position instead of selling more than is held |
| `9e74568` | 2026-12-29 05:24 | Answer "how much can I buy" with a size |
| `61eba11` | 2026-12-29 05:29 | Record what the tests on real prices showed |
| `5bc1e71` | 2026-12-29 05:30 | Bring the report, readiness page, and changelogs up to date |
| `09d6e1c` | 2026-12-29 05:43 | Fix monthly prices, holiday gaps, and a timeout found on real prices |
| `3975747` | 2026-12-29 05:46 | Make two tests independent of how fast the machine is |
| `9202b6f` | 2026-12-29 06:01 | Add a one-click start file and an MCP connection for AI apps; check Windows and macOS on GitHub |
| `0f89d5c` | 2026-12-29 06:23 | Add a connection file for the Claude app, and fix what Windows and a busy computer showed |
| `b51d905` | 2026-12-29 06:25 | Start on Windows also when nobody can answer the question about Upstox |
| `434961a` | 2026-12-29 06:46 | Make price ranges follow today's swings and show their record; keep data outside the download |
| `90c8db9` | 2026-12-29 06:57 | Answer how far a price could move with a range and its record |

## Faults found on real prices

On 29 December 2026 the application was used on real coin, currency, and Indian share prices. These faults showed. All
are fixed, and each that concerns a calculation or an answer has a test.

- Several agents took luck for a pattern. On prices made by pure chance, statistical arbitrage claimed one in 95 of 100
  cases, hidden market states in 94, and regime detection in 68. They now do so in 0, 0, and 4
  ([table](docs/READINESS.md#tried-on-real-prices)).
- Daily currency rates came from a blend of several central banks, which made the volatility of EUR/USD look like 3.1%
  a year instead of about 5.7%. The rates now come from the European Central Bank alone.
- The assistant suggested selling 210 Reliance shares to someone who held 40. It now points to the open position, and
  a new order leaves room for what is already held.
- The assistant did not know "bitcoin" or "Reliance" by name, and answered one question about a coin with the risk of the
  account.
- Ether and Cardano had only 299 days of history, because Coinbase sends 300 bars at a time, so seven strategy agents
  had nothing to work with. The pages are now joined, and the source with the most history is chosen.
- Order plans were always for buying the smallest quantity. They now follow the side and quantity in the question, what
  is held, or the risk limit.
- Cheap coins lost decimals: small quantities and prices were cut to a few digits.
- A market that never closes showed a next opening time, and one missing price source repeated its reason on every row.
- When no price was available, the answer did not say so plainly or name what to set.
- Monthly bars of Indian shares were always refused, because the request began before the source's first day (1 January
  2000), and the System page then called the source failing.
- The 14 exchange holidays of 2025 were reported as missing prices. A year whose holidays are not loaded is no longer
  judged.
- On a new installation, the comparison with other shares could run out of time. Indian shares are now downloaded side
  by side, and once instead of twice.

## Faults found on Windows and on a busy computer

On 29 December 2026 GitHub ran the application on Windows for the first time, and the tests ran beside heavy work.

- Reading the text of a screenshot took over 20 seconds and failed when the computer was busy, because the text reader
  started a thread for every processor. With one thread it takes about 1.5 seconds then, and 0.3 seconds otherwise.
- The text reader was not found in the folder that its Windows installer uses.
- The signature of a release did not match its list of checksums, because Windows wrote other line endings.
- Packages could not be installed in a long download folder, because Windows refuses paths over 260 characters.
- Starting the application a second time ended in an error. It now opens the page that is already running.
- The first start stopped when nobody could answer its question.
- A newer download would have begun with an empty account, because data was kept in the downloaded folder.

These would have shown only on a home computer. They were found by comparing it with GitHub's machine:

- A percent sign in the name of the folder stopped the start, because the database upgrade took it for a variable.
- The window of Windows 10 stops a program after a click into it. The application writes a line there for every request,
  so its pages would have stopped answering. The start file now turns this off.
- Smart App Control of Windows 11 can block the start file and the packages. The guide and the window now say what to do.
- XGBoost counted as available when it was installed, also when its library could not load. That agent then failed.

Two weaknesses showed when the price ranges were measured on real history:

- The range for 9 of 10 cases held only about 80% of the time in nervous markets, because it replayed past moves as they
  were. It now sizes them for today's swings ([figures](docs/READINESS.md#tried-on-real-prices)).
- The assistant answered "How far could Reliance move in a month?" with the trend. It now gives a range and its record.

## Version 5

| Commit | Time | What changed |
|---|---|---|
| `e607121` | 2026-12-29 10:53 | Rename to APEX-QUANTUM TRADING SYSTEM 5.0.0 with a new workstation |
| `6cbdd34` | 2026-12-29 11:03 | Record the baseline audit before the 5.0.0 work |
| `0996364` | 2026-12-29 15:23 | Work in progress: broker connections and order gateway |
| `024cc09` | 2026-12-29 16:57 | Connect broker accounts behind one order gateway |
| `f6e87f5` | 2026-12-29 17:02 | Say 'none' where a broker has no adapter |
| `9b73294` | 2026-12-29 17:11 | List the picture-code package for development too |
| `b2b95c2` | 2026-12-30 07:14 | Add the AI council and the agent command center |
| `48a6ab8` | 2026-12-30 07:48 | Add voice and the desktop companion |
| `b558d11` | 2026-12-30 07:53 | Let the companion be ended from the command line |
| `bd60fb9` | 2026-12-30 08:19 | Strategy lab: three separate parts, paper trials, and no real order for an unproven strategy |
| `9b03a61` | 2026-12-30 12:09 | Every listed share, fund, index, and future, and prices that are checked before use |
| `b6b7a59` | 2026-12-30 12:40 | Read official news and dates, with source, time, and what is confirmed |
| `33152fb` | 2026-12-30 13:10 | Say what needs attention, follow every step by reference, and back up every day |
| `79e8642` | 2026-12-30 13:19 | Threat model, and five gaps closed that it found |
| `eb84ce8` | 2026-12-30 13:38 | A report made from the results, a level for every test, and a third less memory |
| `deeba89` | 2026-12-30 19:20 | Read chart pictures and compare them with real prices |

### Faults found while building version 5

- One person could take every live connection of the server, and a live connection took messages of any size.
- A website could have called a server on the same computer under a name of its own (DNS rebinding), and two local
  addresses were allowed to call it without need.
- A stranger on the same network could have made the first account, the administrator, of a new installation.
- A single wildly wrong price in a history only lowered its quality score. It is now set aside and used nowhere.
- A restore could not write over a damaged database, which is when it is needed most.
- Two test files with the same name stopped the tests on GitHub, and one test failed there because the application was
  still running from an earlier step. Neither was a fault of the application.
- A comparison with the request, line by line, found one part missing after all others were done: reading chart
  pictures. Before that, only the words and a few straight lines of a picture were read.
- The first version of that reader called real candles different where a band in their color ran over them, and it took
  a Bitcoin chart full of lines for a changed one. A second look at the pixels cured both
  ([figures](docs/VERIFICATION_REPORT.md#reading-chart-pictures)).
- Some thousand strange pictures showed more. The distance between candles that touch was measured wrongly in 1 of 11
  difficult charts, and a real chart was then called different. A chart turned upside down was accepted as a real one,
  because a loose fit was enough. In very grainy pictures the text reader saw prices that were not there, took 20
  seconds, and once this ended in an error. A title that began left of the first candle was read only half, which gives
  another name. All of it is corrected, and each fault has a test.
- The System page could show a list of what needs attention that was up to two seconds old, so an emergency stop set a
  moment before was missing until the next look. It now looks anew every time.
- While a market was open, the candle that was still moving disappeared from the chart after a minute, on every bar
  size, because the bars then came from the local database, which holds only finished ones. The day chart so ended with
  the day before. The candle of today now comes from the same source every time, and the week and the month count it.
- A chart picture that was taken before its last candle was finished was called partly different once the real candle was
  finished (48 of 60 tried). Such a candle has the same open and lies within the range of the real one, so it can be
  told from a changed one. Of 120 such pictures none is called different now, and of 120 with a changed last candle 119
  are, while a word lies over the last one.
- A back-test of an index future with 10 lakh rupees made no trade, because one contract is worth more, and the answer
  was only "no evidence of an edge". A test without a trade now says why: too little money for the smallest order, a
  stop that risks more than allowed, too little traded in a day, or no signal. The comparison of all strategies says the
  same, and it can be given the starting money.
- A request with a field that does not exist was accepted, and the field was left out in silence. An order from another
  program with a misspelled "stoploss" would so have gone on without its stop. Every such request is refused now, with
  the name of the field. The pages of this program never sent one.
- Pages rest while another tab is in front. Coming back, a chart could show old candles for up to a minute, and the
  news for up to five. Everything is now read again at once, and a price connection that went silent, as after the
  computer slept, is opened again within seconds.
- News about a company came only when somebody looked at the share. With a real Upstox account signed in, the Indian
  shares on the watchlist are now read by themselves about every 15 minutes, as the official feeds are.
- The hours below the line of an intraday back-test ran into each other. They have more room now.
- Emptying the stop or the target of a paper position answered "saved", although nothing had changed. The page now says
  that they can be moved, but not removed.
- For some hours after midnight Upstox answers from copies it made before the last close was added. The watchlist then
  showed the close before, while a chart of the same share had the new one. A newer close that is already stored is now
  used.
- A question to the assistant about one exact future, such as NIFTY-25JAN27.FUT, was answered about the index. A
  complete symbol now always means itself, and one that is in no list is named as unknown.
- The assistant proposed to buy an index. Nobody can buy one, so it now says that and names a fund that follows it.
- Of 28 questions that a beginner asks, 13 got only "Which instrument do you mean?". The assistant now explains about 70
  words of trading and the first steps, knows opening hours, holidays, and the end and size of a future, and puts the
  direct answer before the checks. A misspelled name gets a question back. A new answer stands right under the form.
