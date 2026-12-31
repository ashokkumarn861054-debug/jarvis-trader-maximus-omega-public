"""What somebody asks who has never traded: words, first steps, hours, holidays, and how to do things here.

None of these questions may end in "Which instrument do you mean?", and none of the answers may invent a figure.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from core.contracts.vocabulary import Timeframe
from services.agents.glossary import _MEANINGS, how_to, is_priced, meaning_in, small_talk
from services.agents.market_facts import asks_contract, asks_hours, contract_lines, hours_lines, session_line
from services.agents.planner import classify
from services.agents.platform import Caller
from services.agents.supervisor import Supervisor
from services.markets import instruments
from services.markets.listings import Kind, Listing
from services.markets.names import nearly_named
from tests.agents.test_supervisor import Model
from tests.support.server import SHARE, Person, Server, running_server

_people = itertools.count()
ALL_SCOPES = frozenset({"read", "analyze", "demo", "manage"})


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path) as running:
        yield running


def ask(server: Server, question: str, who: Person | None = None) -> dict[str, Any]:
    user = (who or server.person(f"beginner{next(_people)}")).user_id
    data = server.container.agent_platform.session(Caller(user, "trader", ALL_SCOPES))
    return server.container.supervisor.ask(data, question)


# Words -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "begins"),
    [
        ("What is RSI?", "The RSI compares"), ("what is a stop-loss", "A stop loss is a price"),
        ("What does leverage mean?", "Leverage means"), ("Explain Bollinger bands", "Bollinger bands are"),
        ("meaning of drawdown", "The drawdown is"), ("How does short selling work?", "Short selling is"),
        ("What is VWAP in trading?", "The VWAP is"), ("What are futures and options?", "F&O means"),
        ("What is the difference between NSE and BSE?", "Both are stock exchanges"),
        ("What is the repo rate?", "The repo rate is"), ("what is a SIP", "In a SIP"), ("What’s an ETF?", "An ETF is"),
    ],
)  # fmt: skip
def test_a_word_is_explained_without_any_instrument(server: Server, question: str, begins: str) -> None:
    answer = ask(server, question)
    assert (answer["task"], answer["status"], answer["agents"], answer["instrument"]) == ("help", "ok", [], None)
    assert answer["answer"].startswith(begins)


@pytest.mark.parametrize(
    "question",
    ["What is the RSI of TCS?", "what is the trend of Nifty", "What is happening?", "What is the price of gold?",
     "explain the fall of TCS", "What is my win rate?", "What is Reliance?"],
)  # fmt: skip
def test_a_question_about_more_than_the_word_is_not_answered_with_the_word(question: str) -> None:
    assert meaning_in(question) is None
    assert classify(question) != "help"


def test_every_word_is_found_in_the_ways_people_ask_for_it() -> None:
    names = [name for group in _MEANINGS for name in group]
    assert len(names) == len(set(names)), "no word has two meanings"
    for group, text in _MEANINGS.items():
        for name in group:
            for form in (
                "What is {}?",
                "what is a {}",
                "Explain {}",
                "What does {} mean?",
                "What is the meaning of {}?",
            ):
                assert meaning_in(form.format(name)) == text, form.format(name)
        assert text.endswith(".") and len(text) <= 330
        assert "—" not in text
    # Nothing here promises anything.
    assert not any(word in " ".join(_MEANINGS.values()).lower() for word in ("guarantee", "risk-free", "always wins"))


def test_a_word_with_a_price_gets_both(server: Server) -> None:
    server.provider.set_closes("NIFTY50", Timeframe.D1, [25_000.0 + 10 * (i % 7) for i in range(400)])
    server.provider.set_price("NIFTY50", 25_100.0)
    assert is_priced("What is Nifty?")
    answer = ask(server, "What is Nifty?")
    lines = answer["answer"].splitlines()
    assert lines[0].startswith("The Nifty 50 is an index of 50")
    assert lines[1].startswith("NIFTY50 (Nifty 50) is at 25,100.00")


@pytest.mark.parametrize("question", ["What is a stop loss?", "How do I start trading?", "When is the next holiday?"])
def test_a_fixed_text_never_asks_a_model_that_costs_money(server: Server, question: str) -> None:
    model = Model(plan=AssertionError("asked"), commentary=AssertionError("asked"))
    supervisor = Supervisor(server.container.agent_runner, model)  # type: ignore[arg-type]
    user = server.person("saver").user_id
    data = server.container.agent_platform.session(Caller(user, "trader", ALL_SCOPES))
    answer = supervisor.ask(data, question)
    assert (answer["status"], answer["answer_by"], model.prompts) == ("ok", "rules", [])


# First steps -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "says"),
    [
        ("How do I start trading?", "Start with paper trading"), ("I am new to this", "Start with paper trading"),
        ("How do I buy shares?", "Start with paper trading"), ("What should I do now?", "Start with paper trading"),
        ("How do I place an order?", "press Check risk and cost, and then Place paper order"),
        ("How do I add money?", "nothing is paid in or out"), ("Withdraw my profit", "nothing is paid in or out"),
        ("Reset my account", "press Start again"), ("How do I connect Upstox?", "Open the Brokers page"),
        ("How do I set an alert?", "On the Alerts page"),
        ("How do I cancel an order?", "every waiting order has Cancel"),
        ("Is this real money?", "its money is not real"), ("Can I lose money?", "losses are common"),
        ("How much money do I need to start?", "Paper trading costs nothing"),
        ("How much can I earn per day?", "Nobody can say"), ("Will I become rich?", "Nobody can say"),
        ("Do you guarantee a profit?", "Nobody can say"), ("How do I change my password?", "The Settings page"),
    ],
)  # fmt: skip
def test_the_first_steps_are_explained(server: Server, question: str, says: str) -> None:
    answer = ask(server, question)
    assert (answer["task"], answer["agents"]) == ("help", [])
    assert says in answer["answer"]


def test_the_buttons_that_the_answers_name_are_on_the_pages() -> None:
    web = Path(__file__).parents[2] / "apps" / "web"
    pages = "\n".join(p.read_text(encoding="utf-8") for p in sorted((web / "js").rglob("*.js")))
    for name in (
        "Check risk and cost",
        "Place paper order",
        "Size it by risk",
        "Start again",
        "Move stop",
        "Strategy lab",
    ):
        assert name in pages, name


def test_how_to_does_not_answer_for_an_instrument(server: Server) -> None:
    assert how_to("Which strategy worked on Reliance?") is None
    plan = ask(server, f"How do I buy {SHARE}?")
    assert plan["task"] == "execution"
    assert plan["answer"].splitlines()[0].startswith("Plan to buy ")


@pytest.mark.parametrize(
    ("words", "says"),
    [("Good morning", "Hello."), ("hi jarvis", "Hello."), ("thanks", "You are welcome."), ("ok thank you!", "You are")],
)
def test_a_greeting_gets_a_friendly_word_and_a_question_back(server: Server, words: str, says: str) -> None:
    answer = ask(server, words)
    assert answer["status"] == "needs_instrument"
    assert answer["answer"].startswith(says)
    assert small_talk("hello how is nifty today") is None, "a question after a greeting is a question"


# Hours and holidays ----------------------------------------------------------------------------------------------

_THURSDAY = datetime(2026, 12, 31, 6, 0, tzinfo=UTC)  # 11:30 AM in India


def test_the_next_holidays_and_the_usual_hours_come_from_the_calendar() -> None:
    lines = hours_lines(_THURSDAY, "When is the next holiday?")
    assert lines[:3] == [
        "The Indian share market is open until 3:30 PM India time.",
        "On a usual day it is open from 9:15 AM to 3:30 PM India time, Monday to Friday.",
        "The next holidays on a weekday: Tuesday, 26 January 2027 (Republic Day); Wednesday, 10 March 2027 (Id-Ul-Fitr "
        "(Ramadan Eid)); Monday, 22 March 2027 (Holi).",
    ]
    assert "The next holiday on a weekday: Tuesday, 26 January 2027 (Republic Day)." in hours_lines(
        _THURSDAY, "What time does the market open?"
    )


def test_a_list_of_holidays_that_ends_says_so() -> None:
    last = hours_lines(datetime(2027, 11, 1, 6, 0, tzinfo=UTC), "next holiday")
    assert "No later holiday is known: the list in this application ends with 2027." in last
    after = hours_lines(datetime(2028, 2, 1, 6, 0, tzinfo=UTC), "next holiday")
    assert any(line.startswith("The list of holidays of National Stock Exchange of India is not in") for line in after)


def test_another_exchange_has_its_own_hours_with_the_time_in_india() -> None:
    usa = hours_lines(_THURSDAY, "Is the US market open?")
    assert usa[0] == "The US share market is closed. It opens today at 9:30 AM New York time (8:00 PM in India)."
    assert "(New Year's Day)" in usa[2]
    metals = hours_lines(_THURSDAY, "When does MCX close?")
    assert metals[0] == "The commodity exchange MCX is open until 11:30 PM India time."
    assert metals[2].startswith("The list of holidays of Multi Commodity Exchange of India is not in this application.")
    assert session_line(_THURSDAY) == "The Indian share market is open until 3:30 PM India time."


@pytest.mark.parametrize(
    ("question", "hours"),
    [
        ("When is the next holiday?", True), ("Is the market open today?", True), ("market timings", True),
        ("What time does NSE close?", True), ("trading hours", True), ("How is the market today?", False),
        ("When should I close my trade?", False), ("open interest of Nifty", False), ("closing price of TCS", False),
    ],
)  # fmt: skip
def test_a_question_for_the_hours_is_told_from_others(question: str, hours: bool) -> None:
    assert asks_hours(question) is hours


def test_the_hours_need_no_agent_and_no_price(server: Server) -> None:
    answer = ask(server, "When is the next holiday?")
    assert (answer["task"], answer["agents"], answer["data"]["real"]) == ("market_overview", [], None)
    assert "Now, against the previous close:" not in answer["answer"]


# Contracts -------------------------------------------------------------------------------------------------------


def test_the_end_and_the_size_of_a_future_come_from_the_exchange_list(monkeypatch: pytest.MonkeyPatch) -> None:
    row = Listing(
        symbol="NIFTY-25JAN27.FUT", kind=Kind.FUTURE, name="Nifty 50 futures, 25 Jan 2027", exchange="XNSE",
        segment="NSE_FO", key="NSE_FO|1", tick=0.1, size=65.0, underlying="NIFTY50", expiry=date(2027, 1, 25),
    )  # fmt: skip
    monkeypatch.setattr(instruments, "_listed", {row.symbol: row})
    lines = contract_lines("NIFTY50", _THURSDAY)
    assert lines[0] == (
        "The next future on Nifty 50 to end is NIFTY-25JAN27.FUT. It ends on Monday, 25 January 2027 (in 25 days). One "
        "contract is 65 times the price."
    )
    assert contract_lines(row.symbol, datetime(2027, 1, 24, 6, 0, tzinfo=UTC))[0].startswith(
        "NIFTY-25JAN27.FUT: It ends on Monday, 25 January 2027 (tomorrow)."
    )
    monkeypatch.setattr(instruments, "_listed", {})
    assert contract_lines("NIFTY50", _THURSDAY)[0].startswith("No list of futures on NIFTY50 is here"), "never invented"
    assert asks_contract("Bank nifty expiry date") and asks_contract("What is the lot size of Nifty?")
    assert not asks_contract("How many lots of Nifty can I buy?")


# News of one office, orders, comparisons, and movers -----------------------------------------------------------------


def test_the_reports_of_one_office_are_shown_when_it_is_named(server: Server) -> None:
    person = server.person("reader")
    items = [
        {"title": "Stability report", "source": "Reserve Bank of India", "affects": ["INR"], "impact": "medium"},
        {"title": "Money market operations", "source": "Reserve Bank of India", "affects": ["INR"], "impact": "low"},
        {"title": "Fed minutes", "source": "Federal Reserve Board", "affects": ["USD"], "impact": "high"},
    ]
    assert person.post("/news/ingest", {"items": items}).json()["added"] == 3
    answer = ask(server, "What did RBI announce?", person)
    lines = answer["answer"].splitlines()
    assert lines[0] == "The newest reports of the Reserve Bank of India, the weighty ones first:"
    assert lines[1].startswith("- Stability report (Reserve Bank of India")
    assert lines[2].startswith("- Money market operations"), "an everyday notice counts when the office is named"
    assert "Fed minutes" not in answer["answer"]
    assert ask(server, "What did SEBI say?", person)["answer"].startswith(
        "No report of the Securities and Exchange Board of India from the last week is here."
    )
    # Asked for a date, the dates stand first.
    when = ask(server, "When is the next Fed meeting?", person)["answer"].splitlines()
    assert when[0].startswith(("Dates ahead:", "No date of the Federal Reserve Board in the next 100 days"))


def test_what_became_of_an_order_and_the_win_rate_come_first(server: Server) -> None:
    person = server.person("trader1")
    assert ask(server, "Did my order go through?", person)["answer"].startswith("You have sent no paper order yet.")
    assert ask(server, "What is my win rate?", person)["answer"].startswith("There is no win rate yet")
    sent = person.post("/demo/orders", server.order(40)).json()
    server.clock.advance(minutes=3)
    server.provider.set_price(SHARE, 1009.9, 1010.1)
    first = ask(server, "Did my order go through?", person)["answer"].splitlines()[0]
    assert first == (
        f"Your newest order, buy 40 {SHARE}, was sent 3 minutes ago: it was filled at {sent['fill_price']:,.2f}, and "
        "the position is open."
    )
    assert person.post(f"/demo/orders/{sent['order_id']}/close").status_code == 200
    rate = ask(server, "What is my win rate?", person)["answer"].splitlines()[0]
    assert rate.startswith("Your win rate is 100%: 1 of 1 closed trade ended with a profit. That is too few trades")


def test_two_names_are_set_side_by_side_with_the_same_figures(server: Server) -> None:
    server.provider.set_closes(SHARE, Timeframe.D1, [900.0] * 400, volume=1e6)
    server.provider.set_closes("TCS.NS", Timeframe.D1, [1100.0] * 400, volume=1e6)
    server.provider.set_price("TCS.NS", 1099.9, 1100.1)
    lines = ask(server, "Which is better, Reliance or TCS?")["answer"].splitlines()
    at = lines.index("Side by side:")
    assert lines[at + 1].startswith(
        f"- {SHARE} (Reliance Industries): 1,000.00 INR, +11.11% today, +11.11% in one month"
    )
    assert lines[at + 2].startswith("- TCS.NS (Tata Consultancy Services): 1,100.00 INR, +0.00% today")
    assert lines[at + 3] == "None of this says which one will do better from here."


def test_the_movers_are_the_watchlist_and_nothing_more_is_claimed(server: Server) -> None:
    person = server.person("watcher")
    assert person.put("/preferences", {"watchlist": [SHARE, "TCS.NS", "INFY.NS"]}).status_code == 200
    for symbol, before, now in ((SHARE, 1000.0, 1010.0), ("TCS.NS", 1000.0, 1050.0)):
        server.provider.set_closes(symbol, Timeframe.D1, [before] * 300, volume=1e6)
        server.provider.set_price(symbol, now)
    lines = ask(server, "Top gainers today", person)["answer"].splitlines()
    assert lines[0].startswith("I have no list of all winners and losers of the day")
    assert lines[1].startswith("- Tata Consultancy Services: 1,050.00 INR, up 5.00%")
    assert lines[2].startswith("- Reliance Industries: 1,010.00 INR, up 1.00%")
    worst = ask(server, "Which shares are falling?", person)["answer"].splitlines()
    assert worst[1].startswith("- Reliance Industries")


def test_the_line_that_was_asked_for_stands_right_after_the_price(server: Server) -> None:
    server.provider.set_closes(SHARE, Timeframe.D1, [950.0 + 5 * (i % 11) for i in range(400)], volume=1e6)
    rsi = ask(server, f"What is the RSI of {SHARE}?")["answer"].splitlines()
    assert rsi[1].startswith("Momentum: RSI is ")
    levels = ask(server, f"What is the support level of {SHARE}?")
    title = next(a["title"] for a in levels["agents"] if a["agent_id"] == "support_resistance")
    assert levels["answer"].splitlines()[1].startswith(f"{title}: ")
    chart = ask(server, f"Show me the chart of {SHARE}")["answer"]
    assert f"The Charts page shows the chart of {SHARE}" in chart


# Spelling --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "symbols"),
    [
        ("relaince share price", [SHARE]), ("nify today", ["NIFTY50"]), ("bitcon price", ["BTCUSD"]),
        ("how is sensax", ["SENSEX"]), ("is there any other news", []), ("should I sell now", []),
        ("Tell me a joke", []), ("hello", []), ("I found it", []),
    ],
)  # fmt: skip
def test_a_misspelled_name_is_only_asked_about(server: Server, words: str, symbols: list[str]) -> None:
    assert nearly_named(words) == symbols
    if symbols:
        answer = ask(server, words)
        assert (answer["status"], answer["instrument"], answer["agents"]) == ("needs_instrument", None, [])
        assert answer["answer"].startswith("Did you mean ") and f"({symbols[0]})" in answer["answer"]
