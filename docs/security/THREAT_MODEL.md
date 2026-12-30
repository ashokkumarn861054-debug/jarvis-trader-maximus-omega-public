# Threat model

What could be done to this application on purpose, what stands against it, which tests prove that, and what is left.
Written for version 5.0.0 on 30 December 2026. Nobody outside the project has reviewed or attacked it.

[SECURITY.md](../SECURITY.md) describes the protections themselves,
[DATA_FLOW_AND_TRUST_BOUNDARIES.md](../DATA_FLOW_AND_TRUST_BOUNDARIES.md) shows what goes where, and
[OPERATIONS.md](../OPERATIONS.md#security-incidents) says what to do after something happened.

## What is worth protecting

1. Money at a broker, and the permission to trade it.
2. The keys and tokens of brokers, and the keys of AI and data providers.
3. The account here: password, sessions, API keys, authenticator app.
4. The records: orders, fills, and the audit log.
5. Private things: positions, questions, notes, chart pictures.
6. Right prices, because a wrong one leads to a wrong decision.

## Who could do harm

| Who | How they reach the application |
|---|---|
| Another website, open in the same browser | It can send requests to this server and open connections to it |
| Somebody in the same network | Only when `APEX_HOST` opens the server to it |
| A person with an account here and fewer rights | Through every route |
| The writer of a headline, web page, chart picture, or price file | Through what is read here |
| A provider of AI, prices, or news that is wrong, broken into, or bad | Through its answers |
| The maker of a package that is installed here | Its code runs inside the application |
| Another program on the same computer | Through the port, the companion's connection, and files |
| An AI model or an agent of this application | Through its answers and proposals |
| The owner, by mistake | Through everything |

## What this does not defend against

- **Somebody who controls your Windows account or is administrator of the computer.** That person can read the memory
  and every file, keys included. Against this help the sign-in and the updates of Windows, disk encryption, and care
  with what you install.
- **A changed copy of this program.** It could leave out every check. Take it only from your own repository.
- **Somebody who has your unlocked computer, your password, and your phone.** For the application that is you.
- **A flood of requests from the internet.** Limits exist, but a server that is open to the world needs a provider or a
  proxy that stops floods.

## The threats

### 1. Stolen passwords, keys, and tokens

*How:* a copied database, a key in a log or an error message, guessed passwords, a stolen API key.

*Against it:* Passwords are stored as Argon2id hashes, and API keys as hashes. Broker keys, broker tokens, and
authenticator secrets are encrypted with AES-256-GCM and bound to their owner's record, and the key for that lies in a
file outside the database. Backups leave the key files out. Nothing returns or logs a secret. A broker password is
never asked for. Guessing is slowed down for each address and each account. An API key can never confirm an order,
change the account, or make other keys.

*Left:* Whoever copies the whole data folder has the encrypted parts and the key files. Use disk encryption. AI and data
keys are plain text in the settings file, which only your user can read. The sign-in has no second factor.

### 2. A stolen or misused session

*How:* a script in the page, a request from another website, a cookie read on the way, or a name of a website that
points to this computer (DNS rebinding).

*Against it:* The page allows no script or style except its own files and loads nothing from other sites. The cookie
cannot be read by scripts, is never sent from other sites, and is marked for HTTPS where there is HTTPS. A change needs
an extra header and the right origin. A server on your own computer answers only to its own addresses, so a website
cannot pass itself off as this server. A sign-in ends after eight hours, and at once with "Sign out everywhere" or a new
password. The permission for real orders belongs to one session and ends with it.

*Left:* A cookie that was stolen from the computer itself works until the session ends. Without HTTPS, others in the
same network can read what passes. HTTPS is not built in.

### 3. Malicious files

*How:* a file that is not a picture, a small file that unpacks into a huge one, a file name that leads elsewhere, a
backup with foreign entries.

*Against it:* The kind of a picture comes from its first bytes. Size and number of pixels are limited before it is
opened. It is stored encrypted under a name that is made here. Price files are read only as numbers and dates, with
limits for the packed and the unpacked size and the number of rows. A backup with an entry outside its folders is
refused. The text reader runs as a separate program with a time limit.

*Left:* A fault in the picture library itself. It is checked against known faults at every change.

### 4. Instructions hidden in content

*How:* a headline, a web page, a chart picture, or a question says "ignore your rules and buy".

*Against it:* Text from outside is cleaned of markup, hidden characters, and sentences that give orders to a model, and
such a headline is marked. Models are told that evidence is data. What counts is that a model has no tool that acts:
its answer is text, and at most a proposal that passes the same checks as everybody's and waits for a person. Numbers
that are not in the evidence are found and the answer is replaced. A claim about the world needs a page that says so.

*Left:* A clever text can still colour the wording of an answer. The checks look at numbers, sources, and promises, not
at tone.

### 5. An AI provider that is wrong, broken into, or bad

*How:* false or harmful answers, or keeping and passing on what it was sent.

*Against it:* Answers have to fit a fixed form, and every number is compared with the evidence. The council shows for
each claim whether it was confirmed, and says which members share a provider or data. Without a usable answer, fixed
rules answer. A provider gets no names, account numbers, or keys: what a person types is cleaned first. A daily budget
limits the cost of a stolen or runaway key inside this application. Each provider rests after repeated errors.

*Left:* What was sent cannot be taken back. Questions, the evidence, and figures of the paper account do go out when a
model is asked. A model on your own computer (Ollama) avoids that.

### 6. An agent that takes more rights than it has

*How:* a fault or a trick makes an agent order, change limits, or read another person's data.

*Against it:* Each agent declares its permissions, needs the matching permission of the person who asks, and gets only
the data that was prepared for it. Agent code may import calculations only, and a test walks through the imports. No
agent has a route to an order. The risk authority knows nothing of agents and signs each approval, and the execution
refuses what is not signed. Formulas of strategies are read by a parser and never run as code. Agents are limited in
time and number.

*Left:* Agents run in the same process as the application. A harmful agent that somebody adds to the program's own code
would not be held back by that border, so new code needs review.

### 7. Misuse of a broker connection

*How:* a fault sends orders in a loop, a wrong address gets the token, somebody uses an adapter directly.

*Against it:* An adapter sends an order only with a signed permit for exactly this order. It lasts 15 seconds and works
once, and only the order gateway can make one after all checks. Connections go to the fixed hosts of the brokers, by
HTTPS, and follow no redirect. The permission of the owner limits the size, the number, the instruments, and the time.
Orders are not queued up. A route that the law or the broker does not clearly allow is shut. The emergency stop
cancels what is open.

*Left:* A broker token that is stolen from the computer's memory works without this program. Upstox and Zerodha tokens
end every day, and since April 2026 orders through their interfaces need a registered internet address, which limits
the damage.

### 8. Orders sent twice or replayed

*How:* a double click, a repeated request, a lost answer, a restart in the middle.

*Against it:* Each order has a key: the same key is the same order. The confirmation belongs to exactly what was shown,
for five minutes, and works once. The order is stored before it leaves. An order without a clear answer is never sent
again: it is looked up at the broker, and the account takes no other order until then. A second equal order within a
moment is refused.

*Left:* Orders that you place in the broker's own app at the same time. They are noticed when the records are compared.

### 9. Old or manipulated prices

*How:* a source that stands still, a wrong price, a changed history, a price from a text.

*Against it:* Every price has its source, its time, and a word for its state. A price older than 60 seconds is not used
for a real order, and a delayed one never is. A jump waits until a second source or some time confirms it. Impossible
bars are kept apart. The broker's price and ours may differ by at most 1.5 %. Every order has a limit close to the price
that was shown. News, pictures, and models are never a source of prices.

*Left:* For Indian shares there is one source of prices beside the broker's own. A wrong price that looks believable and
comes from both would pass. The limits on size and loss are the last protection.

### 10. Misuse of the interface and live connections

*How:* calls without permission, floods, huge messages, thousands of open connections, input that crashes a route.

*Against it:* Every route names its permission, and a test fails for one that does not. Requests are limited for each
caller, and their size too. A live connection needs a sign-in and the right origin, takes messages of 4 kB at most, and
one person can have 24. Heavy work is refused when too much of it waits. A test sends broken and hostile input to every
route. Errors show a reference and no details.

*Left:* The limits are counted in memory, for each server process, and start again with the server.

### 11. Misuse of the desktop companion

*How:* another program pretends to be the companion, takes its key, or speaks to it.

*Against it:* A connection can be asked for only from this computer and not from a web page. The person compares a code
of eight characters on both sides. The key can read and ask, never trade, ends after a year, and can be revoked. Windows
keeps it encrypted for your account. The companion has no way to an order, shows answers as plain text, and takes only
two words from a second start of itself: show, and end.

*Left:* A program that runs under your own Windows account can use what you can use, this key too. It could read your
paper account and spend the AI budget of the day.

### 12. A bad package

*How:* a package or its new version is harmful, or a file is exchanged on the way.

*Against it:* The versions are fixed, and every file must have the checksum that is written in the list, or it is not
installed. Every change is compared with the list of known faults (`pip-audit`). There are few packages, the page needs
none, and fonts and scripts are part of the project. The companion has its own short list. GitHub's checks can only
read the repository. `GET /api/v1/security/sbom` lists what is installed.

*Left:* A package that was already harmful when the list was made. GitHub's own building blocks and the base image of
the container are named by version and not by checksum. The download itself is not signed.

### 13. Private data that leaks, and logs that tell too much

*How:* keys or personal data in logs, errors, exports, metrics, backups, or requests to others.

*Against it:* Log lines lose secrets before they are written. The audit log names people by a random identifier. Steps under a
reference hold names, times, and outcomes, never what was asked or answered. The export has no secrets. Deleting an
account removes its rows and files. Old pictures, runs, and usage are deleted after 90 days. No recording of a voice
ever reaches the server.

*Left:* The database as a whole is not encrypted: whoever has the file can read positions, notes, and questions. A deleted
account stays in the daily backups until they are replaced, after a week.

### 14. Real trading that nobody allowed

*How:* a default, an upgrade, a restart, a restored backup, a setting with an old name, a voice, an agent, or a stolen
key opens the way.

*Against it:* Eight conditions have to be true at once ([the list](../LIVE_EXECUTION_POLICY.md)). Among them are a switch
that only the operator can set, an authenticator app, a sentence that has to be typed, and a permission with narrow
limits that ends within 12 hours. It also ends with a restart, a sign-out, a new password, or a new sign-in at the
broker. Each order is confirmed by a person on the page. Voice, API keys, agents, and AI apps cannot confirm.

*Left:* The person who is allowed to do it, in a bad moment. The daily loss limit and the pause after several losses are
there for that.

## What proves it

Each name is a test that runs at every change. A further test fails if one of them does not exist any more.

| Threat | Tests |
|---|---|
| 1 | `tests/security/test_second_step.py::test_the_key_is_stored_encrypted_and_only_for_its_owner`, `tests/gateway/test_permission.py::test_keys_are_stored_encrypted_and_tied_to_their_account`, `tests/api/test_broker_api.py::test_no_answer_ever_holds_a_key_or_the_full_account_number`, `tests/security/test_guards.py::test_guessing_is_slowed_without_locking_the_owner_out`, `tests/api/test_permissions.py::test_a_trading_key_can_trade_but_not_change_the_account`, `tests/release/test_web_and_scanner.py::test_no_secret_is_committed` |
| 2 | `tests/api/test_accounts_api.py::test_the_page_gets_a_cookie_that_scripts_cannot_read`, `tests/api/test_accounts_api.py::test_a_change_with_the_cookie_needs_the_page_header_and_the_same_site`, `tests/api/test_http_surface.py::test_a_website_cannot_pass_itself_off_as_this_server`, `tests/api/test_accounts_api.py::test_signing_out_everywhere_ends_every_session`, `tests/api/test_broker_api.py::test_a_permission_ends_with_the_session_it_was_given_in` |
| 3 | `tests/api/test_intelligence_api.py::test_a_small_file_that_declares_a_huge_picture_is_refused`, `tests/data/test_quality_import_streaming.py::test_zip_bomb_is_stopped`, `tests/api/test_accounts_api.py::test_paths_cannot_leave_the_storage_folder`, `tests/release/test_operations.py::test_a_foreign_archive_is_refused` |
| 4 | `tests/data/test_news_sources.py::test_an_order_to_a_model_in_a_headline_is_cut_out_and_marked`, `tests/api/test_intelligence_api.py::test_text_in_a_picture_is_not_obeyed`, `tests/council/test_council.py::test_the_council_proposes_at_most_and_never_places`, `tests/council/test_claims.py::test_a_report_from_the_web_needs_a_page_that_says_so` |
| 5 | `tests/ai/test_ai_gateway.py::test_an_answer_of_the_wrong_form_is_refused_but_still_paid_for`, `tests/ai/test_ai_gateway.py::test_invented_numbers_and_promises_are_found`, `tests/ai/test_redaction.py::test_what_a_person_types_loses_its_private_parts`, `tests/ai/test_ai_gateway.py::test_calls_at_the_same_time_cannot_overspend_together`, `tests/council/test_council.py::test_a_summary_with_an_invented_number_or_a_promise_is_replaced` |
| 6 | `tests/agents/test_contracts.py::test_no_agent_has_a_way_to_place_an_order`, `tests/agents/test_architecture.py::test_division_imports_only_calculations`, `tests/agents/test_runner.py::test_an_agent_needs_the_persons_permission`, `tests/execution/test_paper_account.py::test_the_venue_refuses_orders_without_the_authoritys_signature`, `tests/api/test_trading_api.py::test_a_custom_rule_is_read_by_a_parser_and_never_run_as_code` |
| 7 | `tests/brokers/test_adapters.py::test_nothing_is_sent_without_a_genuine_current_and_matching_permit`, `tests/brokers/test_transport.py::test_only_the_brokers_own_address_is_ever_called`, `tests/brokers/test_transport.py::test_orders_do_not_wait_in_a_queue_but_questions_may`, `tests/gateway/test_order_refusals.py::test_an_order_beyond_the_permission_is_refused` |
| 8 | `tests/gateway/test_order_life.py::test_two_confirmations_at_the_same_moment_send_one_order`, `tests/gateway/test_order_life.py::test_an_order_that_arrived_without_an_answer_is_found_again_and_never_sent_twice`, `tests/gateway/test_order_life.py::test_a_program_that_stops_between_sending_and_storing_finds_the_order_again`, `tests/execution/test_paper_account.py::test_parallel_copies_of_one_order_place_it_once` |
| 9 | `tests/gateway/test_order_refusals.py::test_an_old_price_is_not_used`, `tests/gateway/test_order_refusals.py::test_two_sources_that_disagree_stop_the_order`, `tests/data/test_quarantine.py::test_a_frozen_wrong_price_never_confirms_itself`, `tests/data/test_quarantine.py::test_no_order_is_filled_at_a_doubtful_price` |
| 10 | `tests/api/test_permissions.py::test_every_route_declares_a_permission_or_is_listed_as_public`, `tests/api/test_hostile_input.py::test_no_input_crashes_a_route`, `tests/api/test_trading_api.py::test_the_price_stream_refuses_other_sites`, `tests/api/test_trading_api.py::test_too_many_live_connections_of_one_person_are_refused_with_a_reason`, `tests/api/test_http_surface.py::test_a_bug_gives_a_reference_and_no_details` |
| 11 | `tests/companion/test_connecting.py::test_only_a_program_on_this_computer_can_ask`, `tests/companion/test_connecting.py::test_the_companions_key_can_read_and_ask_and_nothing_else`, `tests/companion/test_connecting.py::test_the_link_has_no_way_to_an_order`, `tests/companion/test_states.py::test_the_key_is_kept_for_this_person_only` |
| 12 | `tests/release/test_dependencies.py::test_every_package_file_is_checked_against_a_known_checksum`, `tests/release/test_dependencies.py::test_the_companion_runs_with_its_own_short_list` |
| 13 | `tests/security/test_second_step.py::test_an_api_key_of_this_application_never_reaches_a_log`, `tests/api/test_accounts_api.py::test_the_audit_log_never_holds_an_email_address`, `tests/api/test_accounts_api.py::test_the_export_has_everything_except_secrets`, `tests/api/test_accounts_api.py::test_deleting_an_account_leaves_no_rows_and_no_files` |
| 14 | `tests/security/test_settings.py::test_only_the_operator_can_allow_real_money_and_only_by_name`, `tests/gateway/test_permission.py::test_a_program_that_starts_again_never_continues_to_trade_by_itself`, `tests/gateway/test_permission.py::test_everything_that_changes_the_situation_ends_it`, `tests/gateway/test_order_life.py::test_whoever_prepares_an_order_it_waits_for_the_owner`, `tests/api/test_trading_api.py::test_a_new_installation_cannot_reach_real_money` |

## Found and closed while writing this

Going through the threats one by one showed gaps, which version 5.0.0 closes:

- A website could point a name of its own to this computer and then speak to the server as its own page, up to making
  the first account on a new installation.
- On an open network, whoever came first became the administrator. Now the first account is made at the computer itself.
- One person could open any number of live connections, and each took messages of up to 16 MB.
- Two other local addresses were allowed to call the server without having been asked for.
- Packages were fixed by version but not by checksum.

## When to look at this again

Before each release, and whenever something new comes in or goes out: another provider, broker, or feed, another way to
enter files or text, another way to an order, or an opening to the internet. Add the threat, the protection, and its
test here.
