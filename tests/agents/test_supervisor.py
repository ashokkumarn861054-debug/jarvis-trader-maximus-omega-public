"""The supervisor weighs the agents, proposes at most a paper order, and keeps a language model on a short lead."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from core.contracts.vocabulary import DataClass, Timeframe
from core.exceptions import InvalidRequestError, ProviderUnavailableError
from services.agents.framework import AGENTS, AgentResult, AgentStatus
from services.agents.planner import classify, horizon
from services.agents.platform import Caller
from services.agents.supervisor import Commentary, Plan, Supervisor, _range_sentence
from services.agents.weighing import contradictions, proof_of, proof_sentence, weigh
from services.markets.instruments import get_instrument
from tests.support.server import SHARE, Server, running_server

ALL_SCOPES = frozenset({"read", "analyze", "demo", "manage"})
_people = itertools.count()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path) as running:
        yield running


def result(agent_id: str, stance: float | None, confidence: float, title: str | None = None) -> AgentResult:
    spec = AGENTS[agent_id]
    return AgentResult(
        agent_id, title or spec.title, spec.division, AgentStatus.OK, f"{agent_id} says so.", 1.0, "calculated",
        stance=stance, confidence=confidence,
    )  # fmt: skip


@dataclass
class Reply:
    data: Any
    model: str = "test-model"

    def as_dict(self) -> dict[str, Any]:
        return {"model": self.model}


class Model:
    """Stands in for the AI gateway: returns what the test wrote, whatever was asked."""

    available = True

    def __init__(self, plan: Any = None, commentary: Any = None) -> None:
        self.plan, self.commentary = plan, commentary
        self.prompts: list[str] = []

    def complete(self, request: Any) -> Reply:
        self.prompts.append(request.prompt)
        answer = self.plan if request.schema is Plan else self.commentary
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer)


def ask(server: Server, question: str, model: Model | None = None, **options: Any) -> dict[str, Any]:
    user = server.person(f"asker{next(_people)}").user_id
    supervisor = server.container.supervisor
    if model is not None:
        supervisor = Supervisor(server.container.agent_runner, model)  # type: ignore[arg-type]
    data = server.container.agent_platform.session(Caller(user, "trader", ALL_SCOPES), **options)
    answer = supervisor.ask(data, question)
    answer["orders_after"] = data.account.orders()
    return answer


def test_opinions_are_weighed_by_confidence_and_need_agreement() -> None:
    up = [result("trend", 0.8, 0.8), result("momentum", 0.6, 0.6)]
    assert weigh(up)["label"] == "leans_up"
    split = [result("trend", 0.8, 0.5), result("momentum", -0.8, 0.5)]
    assert weigh(split)["label"] == "mixed"
    assert weigh([result("volatility", None, 0.0)])["label"] == "no_view"
    assert contradictions(split) == ["Trend point up while Momentum point down."]


def test_an_answer_says_whether_any_signal_was_ever_proven() -> None:
    """Trend and momentum describe the past. On prices made by chance they point somewhere just as firmly."""
    opinions = [result("trend", 0.8, 0.8), result("momentum", 0.6, 0.6)]
    assert "Nothing was tested" in proof_sentence(proof_of(opinions))
    signal = replace(result("technical_signal_validation", 0.0, 0.0), data={"useful": False})
    strategy = replace(result("breakout_strategy", None, 0.0), data={"evidence": "weak"})
    failed = replace(result("time_series", None, 0.0), data={"has_edge": True}, status=AgentStatus.FAILED)
    proof = proof_of([*opinions, signal, strategy, failed])
    assert proof == {"tested": [signal.title, strategy.title], "supported": []}
    assert "is not a forecast: none of the 2 tests found anything" in proof_sentence(proof)
    strategy = replace(strategy, data={"evidence": "some"})
    proof = proof_of([*opinions, signal, strategy])
    assert proof["supported"] == [strategy.title]
    assert f"1 of 2 tests found some support for predicting the next move: {strategy.title}." in proof_sentence(proof)


def test_an_execution_question_plans_the_order_it_names(server: Server) -> None:
    named = ask(server, f"How should I buy 40 shares of {SHARE}?")
    assert named["order"] == {"instrument": SHARE, "side": "buy", "quantity": 40.0, "from": "question"}
    assert named["answer"].startswith(f"Plan to buy 40 shares of {SHARE}.")
    plan = next(a for a in named["agents"] if a["agent_id"] == "execution_planning")
    assert "Best way for 40 shares" in plan["summary"]

    unnamed = ask(server, f"How should I buy {SHARE}?")
    size = next(a for a in unnamed["agents"] if a["agent_id"] == "position_sizing")["data"]["quantity"]
    assert unnamed["order"]["quantity"] == size > 1
    assert "You gave no number" in unnamed["answer"].splitlines()[0]

    selling = ask(server, f"How should I sell 40 shares of {SHARE}?")
    assert (selling["order"]["side"], selling["order"]["quantity"]) == ("sell", 40.0)
    guard = next(a for a in selling["agents"] if a["agent_id"] == "market_order_safeguards")
    assert "a price below" in guard["summary"] or not guard["data"]["safe"]


def test_an_answer_without_prices_says_what_to_do_about_it(server: Server) -> None:
    answer = ask(server, "Should I buy silver?")
    assert answer["instrument"] == "XAGUSD"
    assert answer["answer"].startswith(
        "I could not answer this, because no connected source has prices for XAGUSD (Silver"
    )
    assert "No D1 bars" not in answer["answer"]


def test_what_is_held_can_be_closed_but_never_sold_short(server: Server) -> None:
    down = {"label": "leans_down", "confidence": 0.5}
    holder, other = server.person("holder"), server.person("other")
    assert holder.post("/demo/orders", server.order(40)).status_code in (200, 201)

    def propose(user: str) -> dict[str, Any]:
        data = server.container.agent_platform.session(Caller(user, "trader", ALL_SCOPES))
        return server.container.supervisor.propose(data, SHARE, down, [], True)

    held = propose(holder.user_id)
    assert (held["action"], held["instrument"], held["held"]) == ("consider_closing", SHARE, 40)
    assert f"You hold 40 shares of {SHARE}" in held["reason"]
    without = propose(other.user_id)
    assert without["action"] == "no_trade"
    assert f"You hold no {SHARE}" in without["reason"]


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("How much bitcoin can I buy?", "execution"),
        ("How many Reliance shares should I sell?", "execution"),
        ("What position size fits TCS?", "execution"),
        ("How much can I lose on my positions?", "portfolio_risk"),
        ("How much does gold cost?", "market_analysis"),
        ("Should I buy Reliance?", "trade_idea"),
    ],
)
def test_a_question_about_size_gets_a_plan_for_an_order(question: str, kind: str) -> None:
    assert classify(question) == kind


@pytest.mark.parametrize(
    ("question", "shares", "coins"),
    [
        ("How far could Reliance move in the next month?", 21, 30),
        ("What is the possible price range of bitcoin for the next two weeks?", 10, 14),
        ("How much can TCS fall in the next 10 days?", 10, 10),
        ("Where will Reliance be next week?", 5, 7),
        ("What will the price of bitcoin be tomorrow?", 1, 1),
        ("Predict the price of Reliance", 21, 21),
        ("30-day price range for TCS", 30, 30),
        ("daily range of Nifty", 1, 1),
        ("How high could gold go in five years?", 260, 260),
    ],
)
def test_a_question_about_how_far_a_price_could_move_gets_a_range(question: str, shares: int, coins: int) -> None:
    assert classify(question) == "price_range"
    assert horizon(question, get_instrument(SHARE), Timeframe.D1) == (Timeframe.D1, shares)
    assert horizon(question, get_instrument("BTCUSD"), Timeframe.D1) == (Timeframe.D1, coins)


def test_the_time_in_a_question_decides_the_bars() -> None:
    item = get_instrument("BTCUSD")
    assert horizon("How much could bitcoin swing in 5 hours?", item, Timeframe.D1) == (Timeframe.H1, 5)
    assert horizon("How much could bitcoin swing?", item, Timeframe.M15) == (Timeframe.M15, 21)
    assert horizon("How far could it fall, after the last 90 days?", item, Timeframe.D1) == (Timeframe.D1, 21)


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("How much could my portfolio fall next week?", "portfolio_risk"),
        ("How much did Reliance fall today?", "market_analysis"),
        ("How high is the volatility of TCS?", "market_analysis"),
        ("What happened to Reliance last week?", "market_analysis"),
        ("What could be the reason that TCS fell in the last 10 days?", "market_analysis"),
        ("What could be wrong with the server?", "system_check"),
        ("Forecast of the trend", "market_analysis"),
        ("Which strategy works on Nifty?", "strategy_research"),
    ],
)
def test_other_questions_are_not_taken_for_one_about_a_range(question: str, kind: str) -> None:
    assert classify(question) == kind


def test_the_answer_is_a_range_with_its_record(server: Server) -> None:
    answer = ask(server, f"How far could {SHARE} move in the next 10 days?")
    assert (answer["task"], answer["bars_ahead"], answer["timeframe"]) == ("price_range", 10, "D1")
    found = next(a for a in answer["agents"] if a["agent_id"] == "monte_carlo")["data"]
    low, high = found["range_90"]
    assert low < found["last_price"] < high
    first, second = answer["answer"].splitlines()[:2]
    assert first.startswith(f"{SHARE} closed at {found['last_price']:,.2f}. In 9 of 10 cases it should be between")
    assert f"{low:,.2f} and {high:,.2f} in 10 trading days" in first
    assert first.endswith("There is too little history to check such a range."), "the test has only 400 bars"
    assert second.startswith("It does not say which way.") and "the next move" in second
    assert answer["proposal"] is None and answer["orders_after"] == []

    record = {"held": 60, "periods": 80, "verdict": "too_narrow"}
    results = [replace(result("monte_carlo", None, 0.0), data={**found, "track_record": record})]
    assert "held in only 60 of 80 earlier periods, so larger moves" in _range_sentence(SHARE, Timeframe.H1, 1, results)
    assert "in 1 trading hour," in _range_sentence(SHARE, Timeframe.H1, 1, results)
    assert _range_sentence(SHARE, Timeframe.D1, 1, []) == ""


def test_a_model_that_plans_a_range_cannot_leave_the_range_out(server: Server) -> None:
    plan = Plan(task="price_range", instrument=SHARE, agents=["trend", "volatility", "momentum"])
    answer = ask(server, f"How far could {SHARE} move?", Model(plan, ProviderUnavailableError("no text")))
    assert "In 9 of 10 cases" in answer["answer"].splitlines()[0]


def test_a_quantity_carries_its_unit() -> None:
    share, coin = get_instrument(SHARE), get_instrument("BTCUSD")
    assert (share.sized(1), share.sized(40), share.sized(1_500)) == ("1 share", "40 shares", "1,500 shares")
    assert (coin.sized(1), coin.sized(0.005)) == ("1 BTC", "0.005 BTC")


def test_a_trade_question_ends_in_a_proposal_at_most(server: Server) -> None:
    answer = ask(server, f"Should I buy {SHARE}?")
    assert (answer["task"], answer["status"], answer["answer_by"]) == ("trade_idea", "ok", "rules")
    assert answer["proposal"]["action"] in {"no_trade", "consider_paper_order", "consider_closing"}
    assert "Signal check" in answer["proof"]["tested"]
    assert answer["proposal"]["proven"] is bool(answer["proof"]["supported"])
    price, view = answer["answer"].splitlines()[:2]
    assert f"{SHARE} (Reliance Industries) is at 1,000.00 INR" in price
    assert "predict" in view, "the direction never stands without what it is worth"
    if answer["proposal"]["action"] == "consider_paper_order":
        assert answer["proposal"]["requires_your_approval"] is True
        assert answer["proposal"]["order"]["side"] in {"BUY", "SELL"}
    assert answer["orders_after"] == []
    assert "not financial advice" in answer["disclaimer"]


def test_simulated_prices_never_lead_to_a_proposal(tmp_path: Path) -> None:
    with running_server(tmp_path, data_class=DataClass.SIMULATED) as server:
        unasked = ask(server, f"Should I buy {SHARE}?")
        practice = ask(server, f"Should I buy {SHARE}?", simulated=True)
    # Without being asked for, simulated prices are not used at all.
    assert (unasked["data"]["real"], unasked["proposal"]["reason"]) == (None, "There are no prices to judge from.")
    assert practice["data"]["real"] is False
    assert practice["proposal"]["action"] == "no_trade"
    assert "simulated" in practice["answer"]


def test_a_question_without_an_instrument_asks_which(server: Server) -> None:
    answer = ask(server, "Should I buy?")
    assert answer["status"] == "needs_instrument"
    assert ask(server, "Hello there")["status"] == "needs_instrument", "a question about nothing gets a question back"
    both = ask(server, f"Is {SHARE} better than Bitcoin?")
    assert (both["instrument"], both["also_named"]) == (SHARE, ["BTCUSD"])
    assert "Side by side:" in both["answer"].splitlines()
    assert both["answer"].endswith(f"The checks are only about {SHARE}. Ask about BTCUSD separately.")
    assert answer["agents"] == []


@pytest.mark.parametrize("question", ["?", "x" * 2001], ids=["too short", "too long"])
def test_questions_must_have_a_sensible_length(server: Server, question: str) -> None:
    with pytest.raises(InvalidRequestError):
        ask(server, question)


def test_a_model_may_only_choose_agents_that_exist(server: Server) -> None:
    plan = Plan(task="market_analysis", instrument=SHARE, agents=["trend", "place_live_order", "momentum", "volume"])
    answer = ask(server, f"Look at {SHARE}", Model(plan=plan, commentary=ProviderUnavailableError("offline")))
    assert answer["planned_by"] == "test-model"
    assert [a["agent_id"] for a in answer["agents"]] == ["trend", "momentum", "volume"]
    assert answer["answer_by"] == "rules"
    assert answer["answer_checks"] == ["offline"]


@pytest.mark.parametrize(
    "text",
    ["The price will reach 98765.4 next week.", "This trade is a guaranteed profit."],
)
def test_a_model_answer_with_made_up_numbers_or_promises_is_not_shown(server: Server, text: str) -> None:
    plan = Plan(task="market_analysis", instrument=SHARE, agents=["trend", "momentum", "volume"])
    answer = ask(server, f"Look at {SHARE}", Model(plan=plan, commentary=Commentary(answer=text, against=[])))
    assert answer["answer_by"] == "rules"
    assert answer["answer"] != text
    assert answer["answer_checks"]


def test_a_model_answer_that_sticks_to_the_evidence_is_shown(server: Server) -> None:
    plan = Plan(task="market_analysis", instrument=SHARE, agents=["trend", "momentum", "volume"])
    words = Commentary(answer="The agents do not give a reason to trade.", against=["Volume is thin."])
    model = Model(plan=plan, commentary=words)
    answer = ask(server, f"Look at {SHARE}", model)
    assert (answer["answer_by"], answer["answer"]) == ("test-model", words.answer)
    assert "Evidence:" in model.prompts[-1]


def test_an_unknown_task_from_the_model_falls_back_to_the_rules(server: Server) -> None:
    model = Model(plan=Plan(task="move_money", instrument=None, agents=[]), commentary=ProviderUnavailableError("no"))
    answer = ask(server, "How is my portfolio risk?", model)
    assert (answer["task"], answer["planned_by"]) == ("portfolio_risk", "rules")


def test_answers_are_kept_for_the_person(server: Server) -> None:
    person = server.person("bella")
    made = person.post("/assistant/ask", {"question": "Is the system healthy?"}).json()
    listed = person.get("/assistant/answers").json()
    assert made["session_id"] in str(listed)
    other = server.person("carl")
    assert other.get(f"/assistant/answers/{made['session_id']}").status_code == 404
