# Engineering decisions

The choices that shape this build, and why. Change one only with a reason at least as good.

| Decision | Why | What it costs |
|---|---|---|
| Rebuild inside the existing repository, keeping Python and FastAPI | The stack was sound; the faults were in the logic | History mixes old and new code |
| One application with an optional worker, not several services | Small enough to run on one cheap server and easy to test whole | Scaling out needs shared rate limits first |
| SQLite by default, PostgreSQL supported, Alembic migrations | Runs on a laptop with nothing to install and on a server with a real database | Both have to be tested |
| Plain JavaScript web app with a strict content security policy, installable on phones | No build step, no third-party scripts, works on every listed device | More code by hand than with a framework |
| Calculations are done by code; a language model only classifies, plans, and writes | A model cannot be trusted with numbers, and everything must work without one | Answers are plainer without a model |
| A model's text is shown only if its numbers appear in the evidence and it promises nothing | Stops invented figures reaching the reader | Some harmless sentences are dropped |
| Agents are functions with declared inputs, outputs, needs, and limits | Each can be tested on its own, and 130 of them do not need 130 models | Adding one takes a test and a description |
| No agent or strategy can place an order or run text as code | Keeps the risk layer impossible to go around | An agent can only propose |
| Every paper order needs a signed approval from the risk authority for that exact order | One door, checked by the execution side | An order cannot be edited after approval |
| Real orders exist from 5.0.0 on, behind one gateway, off by default | The request of 29 December 2026 asks for the ability and forbids uncontrolled use. Until 4.4.0 there was no code for it | About 3,000 more lines whose faults could cost money, so they have the most tests |
| A broker connection sends only with a signed permit for exactly that order, once, within 15 seconds | No other part of the program can send, even by mistake | Every path has to go through the gateway |
| An order without a clear answer is never sent again, and blocks its account | Sending twice is worse than waiting | The owner may have to look at the broker's website |
| Permission for real orders ends with the time, a restart, an update, a new sign-in, or a sign-out | A forgotten permission must not outlive the person's attention | It has to be given again, at most every 12 hours |
| Market orders leave as limit orders near the price that was shown | A thin market cannot fill them far away | In a fast market they may stay open |
| A person confirms each real order with a password-protected session, never a voice, a key, or an agent | Speech and keys can be copied or misheard | No unattended trading |
| Broker passwords and PINs are never asked for | A token can be withdrawn, a password opens everything | Brokers that offer only that way (Angel One, IG) have no adapter |
| The older boundary module and the OANDA sandbox adapter were replaced | `live_boundary.py` only said "no", and the adapter was not connected to anything. Their tests were carried over | None |
| Prices come only from named sources or imported files; "no data" is a normal answer | The earlier release showed made-up prices as real | Some pages are empty until a source is set up |
| Where a price bar does not say what happened first, assume the worse outcome | Results should err against the strategy | Back-tests look weaker |
| The paper account and the back-tester share fill and fee rules | A tested strategy is then paper-traded on the same assumptions | A change affects both |
| API keys can read, analyze, and paper-trade, never manage or administer | A leaked key cannot take over an account | Automation cannot change settings |
| Audit entries are chained and signed with the server's secret | Edits and deletions are detectable | Losing the secret makes old entries unverifiable |
| NSE files are imported by hand, and Upstox closes registration | Their terms allow private use only, or no automated collection | Less convenient |
| Machine-learning libraries are used for research results only | Too little data to trust them with orders | No model-driven trading |
| Claude models are reached only with an explicit `APEX_ANTHROPIC_API_KEY`, under a daily budget | No accidental spending from credentials found on the machine | One more setting |
| The connection for AI apps has no tool that orders | Text that an AI app reads can mislead it, so orders stay in the person's hands | Paper orders are placed on the Trade page |
| The connection file holds no key; the Claude app asks for it | Files are copied, mailed, and left in Downloads | One more step |
| The start file keeps settings and data in `.apex-quantum` in the user's folder | A newer download finds the account | Deleting the downloaded folder does not delete the data |
| Price ranges replay past moves sized for today's swings, and show how often such a range held | The older range held only about 80% of the time instead of 90% when a market was nervous ([figures](docs/READINESS.md#tried-on-real-prices)) | A little too narrow in calm times |
| Version 5.0.0 with the new name | The names of settings, the data folder, and the MCP server change, which an older setup notices | The old names and the old folder are still understood |
| Earlier status reports were removed | They claimed results the code did not support | Kept in Git history |
