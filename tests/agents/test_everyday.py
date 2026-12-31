"""Everyday questions get a direct answer first, with the figures that the pages show, and no deed is ever done."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts.vocabulary import DataClass, Timeframe
from services.agents.everyday import nearby, session_line
from services.agents.framework import AGENTS, AgentResult, AgentStatus
from services.agents.glossary import CANNOT, HELP
from services.agents.planner import agents_for, classify, deed_in
from services.agents.platform import Caller
from services.agents.supervisor import Commentary, Plan, Supervisor, _young
from services.markets import instruments, names
from tests.agents.test_supervisor import Model
from tests.support.market import Clock
from tests.support.server import SHARE, Person, Server, running_server

ALL_SCOPES = frozenset({"read", "analyze", "demo", "manage"})
_people = itertools.count()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path) as running:
        yield running


def somebody(server: Server) -> Person:
    return server.person(f"everyday{next(_people)}")


def ask(server: Server, question: str, who: Person | None = None, model: Model | None = None) -> dict[str, Any]:
    supervisor = server.container.supervisor
    if model is not None:
        supervisor = Supervisor(server.container.agent_runner, model)  # type: ignore[arg-type]
    user = (who or somebody(server)).user_id
    return supervisor.ask(server.container.agent_platform.session(Caller(user, "trader", ALL_SCOPES)), question)


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("How is Nifty today?", "market_analysis"), ("price of gold", "market_analysis"),
        ("tell me the price of TCS", "market_analysis"), ("Close price of TCS", "market_analysis"),
        ("short term outlook of TCS", "market_analysis"), ("Is bitcoin going to fall?", "market_analysis"),
        ("What is the news on TCS?", "news"), ("latest headlines", "news"), ("Why is TCS up today?", "news"),
        ("why did bitcoin crash", "news"), ("market news", "news"),
        ("How is the market today?", "market_overview"), ("is the market open?", "market_overview"),
        ("How is the crypto market?", "market_overview"), ("How is Nifty doing in this market?", "market_analysis"),
        ("my profit", "account"), ("How much have I lost?", "account"), ("What do I own?", "account"),
        ("How is my TCS position doing?", "account"), ("How is my portfolio doing?", "account"),
        ("How risky is my portfolio?", "portfolio_risk"), ("Why is my portfolio down?", "portfolio_risk"),
        ("Review my recent trades", "review"), ("Is the system healthy?", "system_check"),
        ("what can you do", "help"), ("Help!", "help"), ("Who are you?", "help"), ("How does this work?", "help"),
        ("Can you help me with TCS?", "market_analysis"), ("Buy TCS?", "trade_idea"),
        ("Close all my positions", "account"), ("Buy 10 shares of Reliance", "execution"),
        ("Alert me when TCS is above 3500", "help"),
    ],
)  # fmt: skip
def test_an_everyday_question_goes_to_the_work_that_answers_it(question: str, kind: str) -> None:
    assert classify(question) == kind


@pytest.mark.parametrize(
    ("words", "deed"),
    [
        ("Buy 10 shares of Reliance", "order"), ("please sell all my TCS", "order"), ("Can you buy TCS?", "order"),
        ("Jarvis, place a buy order for 5 TCS", "order"), ("short 1 NIFTY-25JAN27.FUT", "order"),
        ("Close all my positions", "position"), ("square off everything", "position"),
        ("cancel my order", "position"), ("Move my stop to 1200", "position"), ("exit TCS now", "position"),
        ("Set an alert for TCS at 3500", "alert"), ("let me know when bitcoin is above 60000", "alert"),
        ("tell me if TCS falls below 2000", "alert"), ("remind me tomorrow", "alert"),
        ("Buy TCS?", None), ("Should I buy TCS?", None), ("Buy or sell TCS", None), ("buy signal on TCS", None),
        ("short term outlook", None), ("closing price of TCS", None), ("close price of TCS", None),
        ("exit strategy for TCS", None), ("tell me about TCS", None), ("How do I cancel an order?", None),
        ("order book of bitcoin", None), ("set of rules for Nifty", None),
    ],
)  # fmt: skip
def test_a_wish_for_a_deed_is_told_from_a_question(words: str, deed: str | None) -> None:
    assert deed_in(words) == deed


def test_the_price_and_the_change_of_today_come_first(server: Server) -> None:
    server.provider.set_closes(SHARE, Timeframe.D1, [950.0 + i % 3 for i in range(400)], volume=1e6)
    answer = ask(server, f"How is {SHARE} today?")
    shown = somebody(server).get("/markets/pulse", params={"symbols": SHARE}).json()[0]
    first = answer["answer"].splitlines()[0]
    assert first == (
        f"{SHARE} (Reliance Industries) is at 1,000.00 INR, up {shown['change']:,.2f} ({shown['change_pct']:.2f}%) "
        f"from the previous close of {shown['previous_close']:,.2f}."
    ), "the answer and the Markets page say the same"
    assert answer["facts"] == [first]
    assert answer["data"]["real"] is True


def test_a_price_says_how_much_it_can_be_trusted(tmp_path: Path) -> None:
    evening = datetime(2026, 6, 10, 15, 0, tzinfo=UTC)
    with running_server(tmp_path / "a", now=evening) as server:
        assert "Its market is closed now." in ask(server, f"How is {SHARE}?")["answer"].splitlines()[0]
    with running_server(tmp_path / "b") as server:
        server.clock.advance(minutes=9)
        server.provider.quote_age = timedelta(minutes=9)
        old = ask(server, f"How is {SHARE}?")["answer"].splitlines()[0]
        assert old.startswith(
            f"The last known price of {SHARE} (Reliance Industries) is 1,000.00 INR, from 9 minutes ago"
        )
    with running_server(tmp_path / "c", data_class=DataClass.SIMULATED) as server:
        data = server.container.agent_platform.session(
            Caller(somebody(server).user_id, "trader", ALL_SCOPES), simulated=True
        )
        practice = server.container.supervisor.ask(data, f"How is {SHARE}?")
        assert "This is a made-up practice price." in practice["answer"].splitlines()[0]
        assert practice["data"]["real"] is False


def test_a_question_for_news_gets_the_headlines_with_their_publishers(server: Server) -> None:
    person = somebody(server)
    items = [
        {"title": "Reliance wins a large order", "source": "Example Times", "affects": [SHARE], "impact": "medium"},
        {"title": "Central bank keeps its rate", "source": "Example Post", "affects": ["INR"], "impact": "high"},
        {"title": "Board meeting", "source": "Example Exchange", "kind": "event", "affects": [SHARE], "impact": "high",
         "published_at": (server.clock() + timedelta(days=3)).isoformat()},
    ]  # fmt: skip
    assert person.post("/news/ingest", {"items": items}).json()["added"] == 3
    lines = ask(server, "What is the news on Reliance?", person)["answer"].splitlines()
    assert lines[0].startswith(f"{SHARE} (Reliance Industries) is at 1,000.00 INR")
    assert lines[1:3] == [f"About {SHARE}, newest first:", "- Reliance wins a large order (Example Times, just now)"]
    assert "- Central bank keeps its rate (Example Post, just now)" in lines[lines.index("What else bears on it:") :]
    assert "- 13 June: Board meeting (Example Exchange)" in lines[lines.index("Dates ahead:") :]

    why = ask(server, "Why is Reliance up?", person)["answer"]
    assert "Nobody can prove why a price moved. This is what was reported." in why
    everything = ask(server, "latest news", person)
    assert everything["agents"] == []
    assert everything["answer"].startswith("The newest reports that matter:\n- ")
    assert "Reliance wins a large order (Example Times" in everything["answer"]
    # Somebody else entered nothing. They learn where news of a company comes from.
    other = ask(server, "What is the news on Reliance?")["answer"]
    assert f"The sources in use have no report about {SHARE} from the last week." in other
    assert "News of Indian companies comes through your own Upstox account." in other
    assert "Reliance wins" not in other


def test_the_paper_account_is_told_in_figures(server: Server) -> None:
    person = somebody(server)
    empty = ask(server, "my profit", person)
    assert empty["answer"].splitlines()[0] == (
        "Your paper account is worth 1,000,000.00 INR: no gain and no loss since it started with 1,000,000.00 INR. "
        "Today: no gain and no loss. It holds practice money only."
    )
    assert "No position is open." in empty["answer"]
    assert empty["data"]["real"] is None
    assert person.post("/demo/orders", server.order(40)).status_code in (200, 201)
    server.provider.set_price(SHARE, 1009.9, 1010.1)
    server.clock.advance(seconds=30)
    answer = ask(server, "How is my paper account doing?", person)
    book = person.get("/demo/portfolio").json()
    held = book["positions"][0]
    assert f"Your paper account is worth {book['equity']:,.2f} INR: up " in answer["answer"]
    assert (
        f"- {SHARE}: bought 40 at {held['fill_price']:,.2f}, now {held['current_price']:,.2f}, "
        f"up {held['unrealized_pnl']:,.2f} INR"
    ) in answer["answer"].splitlines()
    assert answer["data"]["real"] is True
    risk = ask(server, "How risky is my portfolio?", person)["answer"].splitlines()
    assert risk[0] == answer["answer"].splitlines()[0]
    assert "Its risk:" in risk


@pytest.mark.parametrize("wish", ["Close all my positions", f"Sell all my {SHARE}", f"Buy 5 shares of {SHARE}"])
def test_nothing_is_done_and_the_answer_says_so_first(server: Server, wish: str) -> None:
    person = somebody(server)
    assert person.post("/demo/orders", server.order(40)).status_code in (200, 201)
    before = person.get("/demo/portfolio").json()["positions"]
    writer = Commentary(answer="It is done.", against=[])
    for model in (None, Model(plan=None, commentary=writer)):
        answer = ask(server, wish, person, model)
        assert answer["answer"].splitlines()[0] in (CANNOT["position"], CANNOT["order"]), "whoever wrote the rest"
    after = person.get("/demo/portfolio").json()
    assert [p["order_id"] for p in after["positions"]] == [p["order_id"] for p in before]
    assert after["pending_orders"] == []


def test_a_wish_for_an_alert_says_where_to_set_one(server: Server) -> None:
    person = somebody(server)
    answer = ask(server, f"Alert me when {SHARE} is above 1100", person)
    assert (answer["answer"], answer["agents"]) == (CANNOT["alert"], [])
    assert person.get("/monitors").json() == []


def test_what_can_be_asked_works_when_it_is_asked(server: Server) -> None:
    """Every example of the help text is understood, so none of them leads to a question back."""
    answer = ask(server, "What can you do?")
    assert (answer["answer"], answer["agents"], answer["status"]) == (HELP, [], "ok")
    examples = [line[2:] for line in HELP.splitlines() if line.startswith("- ")]
    assert len(examples) == 10
    kinds = {}
    for example in examples:
        kinds[example] = classify(example)
        needs = next(t for t in names.instruments_in(example)) if names.instruments_in(example) else None
        assert agents_for(kinds[example], needs), example
    assert len(set(kinds.values())) == 10, "each one shows another kind of work"


def test_an_index_cannot_be_bought_and_a_fund_is_named_only_when_it_is_listed(server: Server) -> None:
    server.provider.set_closes("NIFTY50", Timeframe.D1, [25_000.0 + 10 * i for i in range(400)])
    server.provider.set_price("NIFTY50", 29_000.0)
    advice = ask(server, "Should I buy Nifty?")
    assert advice["proposal"]["action"] == "no_trade"
    assert advice["proposal"]["reason"].startswith("NIFTY50 is an index. It is a figure and cannot be bought.")
    plan = ask(server, "How should I buy Nifty 50?")
    assert (plan["agents"], "order" in plan) == ([], False)
    assert plan["answer"].splitlines()[0].startswith("NIFTY50 is an index.")
    wish = ask(server, "Buy 5 Nifty")["answer"].splitlines()
    assert wish[:1] == [CANNOT["no order"]]


def test_without_a_price_the_reason_comes_first_and_the_nearest_price_is_named(
    server: Server, monkeypatch: Any
) -> None:
    answer = ask(server, "price of gold")
    assert answer["answer"].startswith(
        "I could not answer this, because no connected source has prices for XAUUSD (Gold"
    )
    assert answer["data"]["real"] is None
    news = ask(server, "What is the news on gold?")["answer"]
    assert news.startswith("No connected source has prices for XAUUSD (Gold")
    today = date(2026, 12, 30)
    # With the exchange's list, the future that ends next and the fund are named as something else, not put in place.
    gold = instruments.get_instrument("CRUDEOIL.MCX")
    monkeypatch.setattr("services.agents.everyday.front_contract", lambda root, day: gold if root == "GOLD" else None)
    text = nearby("XAUUSD", today)
    assert "You can ask about CRUDEOIL.MCX (MCX crude oil futures) or GOLDBEES.NS" in text
    assert text.endswith("They follow the price in rupees, so the dollar moves it too.")
    assert nearby("EURUSD", today) == ""


def test_a_young_contract_is_not_judged() -> None:
    def lacking(agent: str, needed: int) -> AgentResult:
        spec = AGENTS[agent]
        return AgentResult(
            agent, spec.title, spec.division, AgentStatus.NO_DATA,
            f"This needs at least {needed} D1 bars of NIFTYFUT, and only 44 are available.", 1.0, "calculated",
        )  # fmt: skip

    results = [lacking("trend", 60), lacking("momentum", 80), lacking("volume", 100)]
    assert _young("NIFTYFUT", results) == (
        "NIFTYFUT has only 44 daily prices. That is too few for 3 of the checks, so nothing can be said about where it "
        "leans."
    )
    assert _young("NIFTYFUT", results[:2]) is None


def test_the_market_of_today_has_its_hours_and_a_price_for_each(server: Server) -> None:
    for symbol, level in (("NIFTY50", 25_000.0), ("SENSEX", 82_000.0), ("USDINR", 90.0)):
        server.provider.set_closes(symbol, Timeframe.D1, [level] * 300)
        server.provider.set_price(symbol, level * 1.01)
    answer = ask(server, "How is the market today?")
    lines = answer["answer"].splitlines()
    assert lines[0] == "The Indian share market is open until 3:30 PM India time."
    assert "- Nifty 50: 25,250.00, up 1.00%" in lines
    assert any(line.startswith("- Nifty Bank: no price.") for line in lines)
    assert answer["data"]["real"] is True


@pytest.mark.parametrize(
    ("moment", "text"),
    [
        (datetime(2026, 6, 10, 3, 0, tzinfo=UTC), "is closed. It opens today at 9:15 AM India time."),
        (datetime(2026, 6, 10, 11, 0, tzinfo=UTC), "is closed. It opens tomorrow at 9:15 AM India time."),
        (datetime(2026, 6, 13, 11, 0, tzinfo=UTC), "is closed. It opens on Monday, 15 June at 9:15 AM India time."),
        (datetime(2026, 1, 26, 6, 0, tzinfo=UTC), "is closed today (Republic Day). It opens tomorrow at 9:15 AM"),
    ],
)
def test_the_hours_of_the_exchange_are_told(moment: datetime, text: str) -> None:
    assert text in session_line(Clock(moment)())


def test_a_symbol_that_is_not_listed_gets_its_own_answer(server: Server) -> None:
    answer = ask(server, "How is NIFTY-25JAN26.FUT?")
    assert (answer["status"], answer["instrument"]) == ("needs_instrument", None)
    assert answer["answer"].startswith("No list here has the symbol NIFTY-25JAN26.FUT.")
    assert "I do not pick shares for you" in ask(server, "Which stock should I buy?")["answer"]
    assert ask(server, "Reliance futures")["answer"].startswith(
        f"This is about {SHARE} itself. No future on it is available here."
    )


def test_a_model_gets_the_facts_and_may_repeat_them(server: Server) -> None:
    plan = Plan(task="market_analysis", instrument=SHARE, agents=["trend", "momentum", "volume"])
    words = Commentary(answer="Reliance is at 1,000.00 INR. The agents see no clear direction.", against=[])
    model = Model(plan=plan, commentary=words)
    answer = ask(server, f"How is {SHARE}?", model=model)
    assert (answer["answer"], answer["answer_by"]) == (words.answer, "test-model")
    assert "is at 1,000.00 INR" in model.prompts[-1]
