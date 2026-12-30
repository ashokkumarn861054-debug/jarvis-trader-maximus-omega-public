# Operations

For the person who runs the server: what to watch, what to do when something is wrong, backups, new keys, and
upgrades. On your own computer the System page is enough. It shows the same things in words.

## Monitoring

| What | Where |
|---|---|
| What needs attention now, and what to do | System page, top. `GET /api/v1/system/attention` for administrators. The serious findings also arrive as notifications, each once a day at most |
| Is it working | `GET /api/v1/health` (public): database, audit chain, worker |
| Ready for requests | `GET /api/v1/ready`: 200 or 503 |
| Parts, jobs, sources, slow routes | System page, or `GET /api/v1/system/status` |
| What one request or job did, step by step | System page, "Follow a reference", or `GET /api/v1/system/trace/{reference}` |
| Metrics for Prometheus | `GET /api/v1/metrics`; outside development needs `APEX_METRICS_TOKEN` as a bearer token |
| Logs | Standard output; JSON lines in staging and production, secrets removed |
| Audit | `GET /api/v1/audit/verify` and `GET /api/v1/audit/logs` |

**References.** Every answer of the server carries a reference in the header `X-Trace-ID`, and an error message shows
it. The same reference stands in every line of the log, in every entry of the audit log (`reference`), and beside every
step that the request caused: calls to price sources, models, brokers, and news feeds, runs of agents, and new states
of orders. A background job has a reference for each run. The steps are kept in memory (the newest 6,000, and the
newest 600 failures) and hold names, durations, and outcomes, never what was asked or answered.

| To watch | Metric |
|---|---|
| Price sources: answers, failures, speed | `market_data_success_total`, `market_data_failures_total`, `market_data_unavailable_total`, `market_data_call_ms` |
| Live prices: gaps, late and dropped updates | `stream_gaps_total`, `stream_updates_out_of_order_total`, `stream_updates_dropped_total`, `stream_reconnects_total` |
| Prices that were not believed | `prices_set_aside_total` |
| Agents and the council | `agent_runs_total` (with the outcome), `agent_duration_ms`, `council_sessions_total`, `council_duration_ms` |
| AI models | `ai_calls_total` (with the outcome), `ai_call_duration_ms`, `ai_cache_hits_total` |
| Brokers | `broker_calls_total`, `broker_sync_total` (with `differences` and `failed`), `broker_orders_total` (by state) |
| Paper orders and refusals | `paper_orders_total` |
| Requests | `http_request_duration_ms`, `http_requests_total`, `http_rate_limited_total`, `heavy_work_refused_total` |
| Jobs and the audit log | `job_runs_total`, `job_duration_ms`, `audit_chain_valid`, `audit_verification_ms` |

## Runbook

Each chapter has the name of a finding on the System page.

### The fate of an order is unknown

The broker did not answer clearly, so the order may or may not have arrived. The server never sends it again. It asks
the broker for the order by its reference every 15 seconds, and new orders for that account are refused until it
knows.

1. Do not send the order again, here or anywhere else.
2. Look into the broker's own app or website. Is the order there?
3. If it is, wait. The next comparison finds it and closes the question.
4. If the broker answers several times over more than a minute that it does not know the order, the server marks it as
   not sent. Only then decide on a new order.
5. Some test systems of brokers cannot be asked. The page of the order then has the button "I looked at the broker":
   say there what you saw.

### A broker's records differ from ours

A position or a fill at the broker does not match the orders that this program knows. The usual reason is a trade made
in the broker's own app, a split, or a bonus issue. New orders for the account are blocked.

1. Open the account on the Brokers page and read each line that differs.
2. Compare it with the broker's own app. The broker's record counts.
3. When you know the reason, press the button that takes over the broker's numbers. It asks for your password.
4. If you cannot explain a difference, press the emergency stop and ask the broker.

### A broker account could not be compared

The broker did not answer, or the sign-in ended. Upstox and Zerodha sign-ins end every day, by the brokers' rules.

1. If the Brokers page asks for it, sign in again.
2. Until then look for open orders in the broker's own app. Stops that are kept at the broker go on working there.
3. If the broker itself is down, wait. Nothing is sent again by itself.

### An emergency stop is on

Nothing new is sent where the stop applies. The stop survives a restart. Cancelling an order stays possible. The person
who set it can turn it off on the Brokers page, with password and code.

### The audit log was changed from outside

An entry is missing, or it is not the one that was written. The program itself never changes entries.

1. Press the emergency stop, and stop the server.
2. Copy the whole data folder to another disk before anything else, so that the traces stay.
3. Find out who could open the database: other people at this computer, a synchronization service, a repair tool.
4. Restore the newest backup from before the change, and change the secrets ([New keys](#new-keys-and-passwords)).

After the secret key was changed on purpose, older entries are reported as signed with another key. That is not this
finding.

### The background work has stopped

No alert, stop-loss, or waiting paper order is checked. Start the server again. If it happens repeatedly, the log shows
the reason in the line before (`job_failed`). When the worker runs as a separate program (`python -m apps.worker.main`),
start that one.

### A background job is late

The computer was asleep, or it is too busy. After waking up, the jobs run within seconds. If the finding stays, start
the server again.

### A background job fails

The reason stands beside the job on the System page. It is tried again at its next turn.

| Job | Every | What it does |
|---|---|---|
| paper orders, alerts | 15 seconds | Waiting paper orders, stops, targets, and your alerts |
| broker accounts | 15 seconds | Compares accounts with an open order; the others every few minutes |
| attention | 2 minutes | This list |
| news sources | 5 minutes | Reads the official feeds that are due |
| audit check, forecast scores, paper trials, instrument list | 1 hour | |
| retention, daily backup | 1 day | Deletes what is older than the time you set; writes a backup |

### No price source answers

1. Open any website. Without internet there are no prices.
2. On the System page press "Test all now" and read the reasons.
3. "Paused after errors" ends by itself: after one minute at first, and after half an hour at most.
4. The last known prices stay visible, marked **Cached**. Orders, alerts, and paper fills do not use them.

### A price source does not work

Another source covers the same market, or some instruments have no price. The reason says which case it is: a key that
is wrong or has ended, a limit that was reached (it starts again at the time the provider names), or a change of the
provider's format, which needs a newer version of this program.

### Many prices were set aside today

Prices that jump far away, or rows that cannot be right, are kept apart and not used
([MARKETS.md](MARKETS.md#how-wrong-prices-are-kept-out)). Compare one of them with the exchange's own page. If the
source was wrong, nothing has to be done. If the price was right, an administrator can release it on the System page.

### An AI model does not answer

Everything goes on with fixed rules. Check the key and the balance at the provider. Its own words stand beside the
finding. A model that was withdrawn needs a newer version of this program, or another model name in the settings.

### Today's AI budget is nearly used up

At the limit (`APEX_AI_DAILY_BUDGET_USD`) calls stop, and they start again on the next day (UTC). The AI council page
shows what each model has cost.

### Agents wait for their turn

More runs were asked for than the computer does at once. They finish one after the other. A run that waits too long
ends with "timeout" and changes nothing.

### Many agents fail

Look under "Recent problems" on the System page for the reason they share. An agent that fails several times in a row
rests for some minutes by itself.

### A news source cannot be read

It is tried again by itself, each time after a longer pause, up to six hours. If the publisher moved or closed the
feed, switch it off on the News page until a newer version of this program knows the new address.

### The calendar of official dates ends soon

The dates were copied from the publishers' own pages ([MARKETS.md](MARKETS.md#official-dates) says when and how far).
Newer dates come with a newer version of this program. Until then enter an important date on the News page.

For whoever changes the program: `services/news/calendar.py` holds the dates of each series and the page they come
from. Copy new ones from that page, and set `READ_ON`.

### The disk is nearly full

With a full disk no order, audit entry, or backup can be stored. Free some space. Old backups are in `backups` in the data folder, and `APEX_BACKUPS_KEPT` says how many stay.

### Little memory is free

Close other programs, test one strategy at a time, and do not run a local AI model beside the server on a computer with
8 GB or less.

### The processor is busy

A strategy test or many agents at once use the processor for a while. Prices and orders have their own threads and go
on. If nothing was started, look into the task manager for another program.

### The database answers slowly

One short question took more than a quarter of a second. Look for a full or slow disk, and tell the virus scanner to
leave out the data folder.

### The newest backup is old

Press "Back up now" on the System page. If that fails, the message says why, most often because the disk is too full.
The job "daily backup" tells the same for the last try by itself.

## Backup and restore

**By itself.** With a database file (the usual case) the server writes a backup every day into `backups` in the data
folder, checks that the copy is intact, and keeps the newest seven (`APEX_BACKUPS_KEPT`). It also copies the database
just before a new version changes its tables (`apex-before-…`). These copies are on the same disk. They help after a
mistake or a damaged file, and not when the computer is lost, so copy one to another disk from time to time.

They hold the accounts and the paper history, password hashes, and the encrypted pictures and broker sign-ins. They do
**not** hold the keys that open the encrypted parts (`keys` in the data folder). Keep a copy of the keys in another
place. An account that you delete stays in the older backups until they are replaced.

**By hand.**

```bash
python -m scripts.backup create --include-keys          # writes ./backups/apex-backup-<time>.tar.gz
python -m scripts.backup restore backups/<file> --replace   # stop the application first
```

With `--include-keys` keep the archive as carefully as the keys. Without the encryption key, restored pictures and
broker sign-ins cannot be read: sign in at the broker again. PostgreSQL has no daily backup here. It needs `pg_dump`
and `psql` installed for the commands above, and your server's own backups.

**With the start file:** close the window of APEX-QUANTUM. On Windows double-click `restore-backup.bat`; elsewhere run
`python3 start.py --restore`. It lists the backups with their dates, asks for a number and the word YES, and keeps a
copy of what it replaces. Then start again, sign in, and look at the System page. A test makes ten daily backups,
destroys the database, and restores it. Try it once yourself before you depend on it.

**After losing a computer:** install the same version, restore the archive, put back the keys (or set the same
`APEX_SECRET_KEY` and `APEX_ENCRYPTION_KEY_B64`), and start.

## Security incidents

Whatever happened, first stop the damage, then keep the traces, then repair.

| What happened | What to do first |
|---|---|
| Somebody may have used your account here | Change the password (it ends every other session), revoke all API keys in Settings, read your audit log |
| A computer with the program was lost or stolen | At each broker, end the access of the app and change the password there. At each AI and data provider, delete the key. Then restore a backup elsewhere with new keys |
| A broker key or token was seen by others | Delete it at the broker first. Then disconnect the account on the Brokers page and connect it with a new one. Permissions to trade real money end with the old sign-in |
| An order that you did not make | Emergency stop, then the broker's own app and hotline. `GET /api/v1/audit/logs` shows who confirmed an order here, when, and under which reference |
| An AI or data key was seen by others | Delete it at the provider, make a new one, put it into the settings file, and start again |
| A session or API key was stolen | "Sign out everywhere" in Settings, revoke the key |
| A price source sends wrong prices | Emergency stop if real orders depend on it. Take it out of `APEX_MARKET_DATA_PROVIDERS` and start again |
| The secrets of the server were seen | [New keys](#new-keys-and-passwords), all of them |
| A package that the program uses turns out to be dangerous | Stop the server. `GET /api/v1/security/sbom` shows the installed versions. Install the corrected one, and change every key that the server could read |

Then keep a copy of the log and of the data folder, write down the times, and only after that repair or restore. Tell
other people with an account on the server what happened to their data.

## New keys and passwords

| Secret | How to change it | What ends with it |
|---|---|---|
| Your password | Settings, "Change password" | Every other session |
| An API key for a program or the Claude app | Settings: make a new one, then revoke the old one | That program's access |
| The companion's connection | Desktop companion page: "Disconnect", then connect it again | That companion's access |
| Broker key or token | At the broker first, then Brokers page: disconnect, connect again | The permission to trade real money, which has to be given again |
| AI and data keys | At the provider, then the settings file, then start again | Nothing here |
| Authenticator app | Settings, with password and an old code; a lost one is removed on the server's computer with `python -m scripts.manage_users clear-authenticator EMAIL` | Permissions to trade real money |
| `APEX_SECRET_KEY`, or `keys/session.key` | New value, start again | All sessions. Older audit entries are then shown as signed with another key |
| `APEX_ENCRYPTION_KEY_B64`, or `keys/storage.key` | New value, start again. What was stored with the old key is not converted: delete the pictures, connect the brokers again, and set up the authenticator app again | Stored pictures, broker sign-ins, and authenticator apps cannot be read any more |

Change the passwords and keys after every incident, and the broker and AI keys about once a year. Broker sign-ins of
Upstox and Zerodha end every day anyway.

## Upgrading

1. Read the [change log](../CHANGELOG.md).
2. Copy the newest backup to another disk.
3. Get the new code, then `pip install -r requirements.txt` (or rebuild the image). With the start file, unpack the
   new version and start it: it installs what changed, copies the database, upgrades it, and finds your data.
4. `python -m scripts.migrate` (the container and the start file do this themselves).
5. Start, and check `/api/v1/health`.

Upgrading from the earlier release keeps your accounts and paper history: the second migration adds to the first
release's tables. Every old paper order is labelled simulated, because the earlier release made its prices up. A test
upgrades a database from the old schema. Real-money trading is never on after an upgrade: a permission counts only for
the sign-in it was given for and ends by itself.

**From 4.4 to 5.0 with Docker:** the database, its user, and the volumes got new names with the application, so the new
containers start empty. Copy the database before you remove the old ones (not tried on a real installation):

```bash
docker compose exec -T postgres pg_dump -U jarvis --no-owner --clean --if-exists jarvis > old.sql   # old folder
docker compose up -d postgres                                                                       # new folder
docker compose exec -T postgres psql -U apex apex < old.sql
docker run --rm -v OLD_jarvis_data:/from -v NEW_apex_data:/to alpine cp -a /from/. /to/             # the pictures
```

Everywhere else nothing has to be copied: the old folder, database file, and settings are found by their old names.

To go back, install the older version and restore `apex-before-…` from the `backups` folder. `alembic downgrade` exists,
but it drops what the newer version added.

## Troubleshooting

| Problem | What to do |
|---|---|
| "APEX_SECRET_KEY is required" | You set `APEX_ENV` to staging or production. Set the two secrets ([DEPLOYMENT.md](DEPLOYMENT.md)). |
| "The database schema is … Run: python -m scripts.migrate" | Run it, then start. |
| Port already in use | Set `APEX_PORT`. |
| "Registration is closed" | Create the account with `python -m scripts.manage_users create EMAIL`. |
| Forgotten password | `python -m scripts.manage_users reset-password EMAIL`. |
| "Too many failed sign-ins" | Wait 15 minutes. |
| "Something went wrong", with a reference | As an administrator, enter the reference on the System page under "Follow a reference". |
| No price for an instrument | The message names each source and why it failed. Set a key or `APEX_UPSTOX_PRIVATE_USE_ACK`, or import a file. See the System page. |
| A share, fund, or future is not found | The lists of NSE, BSE, and MCX are read once a day with `APEX_UPSTOX_PRIVATE_USE_ACK=true`. The Markets page shows from when they are and can read them again. |
| A price is marked Cached or Historical | The market is closed, or the source is behind. Orders wait or are refused rather than filled on an old price. |
| A price is marked Unconfirmed | It jumped far away from the last one. It is used when a second source shows the same or it stays for two minutes. |
| Screenshot text is not read | Install Tesseract; the result says `unavailable` without it. |
| "This password is one of the first that attackers try" | Use several unrelated words. |
| 429 answers | The rate limit was reached; wait, or raise `APEX_RATE_LIMIT_PER_MINUTE`. |
