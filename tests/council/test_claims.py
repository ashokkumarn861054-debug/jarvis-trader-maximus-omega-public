"""What a member may say, how it is checked, and how repeats and disagreements are found."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from services.ai_gateway.contracts import AISource
from services.council.claims import Claim, check
from services.council.compare import balance, disagreements, groups, overlap
from services.council.evidence import Evidence


def evidence(number: int, agent: str = "momentum", stance: float | None = 0.5, **changes: Any) -> Evidence:
    base = Evidence(
        f"E{number}", agent, agent.title(), "B", "RSI is 61 and momentum points up.", {"rsi": 61.4}, stance, 0.4, True,
        "2026-12-28", ("RELIANCE.NS from Upstox",), None,
    )  # fmt: skip
    return replace(base, **changes)


ITEMS = {
    e.id: e
    for e in (
        evidence(1),
        evidence(2, "volatility", None, says="Yearly volatility is 20%.", values={"volatility": 0.2}),
        evidence(3, "trend", -0.6, says="The averages point down. ADX is 38.", values={"adx": 38.0}),
        evidence(4, "market_structure", -0.5, says="The turning points form a downtrend.", values={}),
    )
}
DESKS = frozenset({"technical"})
NAMES = {"jarvis": "JARVIS", "ultron": "ULTRON", "optimus": "OPTIMUS PRIME", "technical": "Chart desk"}


def claim(text: str = "RSI at 61 points up.", **changes: Any) -> Claim:
    return Claim(**{
        "id": "C1", "member": "ultron", "text": text, "kind": "reading", "direction": "up", "certainty": "medium",
        "evidence": ("E1",), **changes,
    })  # fmt: skip


@pytest.mark.parametrize(
    "said, state, why",
    [
        (claim(), "holds", "agree with the evidence"),
        (claim("RSI at 61.4 points up."), "holds", "agree"),
        (claim("RSI at 74 points up."), "dropped", "nowhere in the evidence"),
        (claim("ADX at 38 points up."), "contested", "not in the part that it names"),
        (claim(direction="down"), "contested", "points the other way"),
        (claim(evidence=("E9",)), "dropped", "does not exist (E9)"),
        (claim("Momentum points up.", evidence=()), "dropped", "names no evidence"),
        (claim("The price will certainly rise."), "dropped", "promises an outcome"),
        (claim("I would wait for the results.", kind="opinion", evidence=()), "opinion", "nothing to check"),
        (claim("Any words", member="technical"), "holds", "Calculated on this computer (E1)"),
    ],
)
def test_a_claim_is_measured_against_the_evidence(said: Claim, state: str, why: str) -> None:
    found = check(said, ITEMS, DESKS)
    assert found.state == state and why in found.why


def page(text: str = "Profit rose 9.4% to Rs 22,146 crore", url: str = "https://www.example.com/a") -> AISource:
    return AISource(1, "Results", url, text, "2026-12-27")


@pytest.mark.parametrize(
    "said, state, why",
    [
        (claim("Profit rose 9.4%.", kind="report", sources=(page(),)), "reported", "Reported by example.com."),
        (claim("Profit rose 12.4%.", kind="report", sources=(page(),)), "dropped", "do not show"),
        (claim("Profit rose 9.4%.", kind="report"), "dropped", "names no page"),
        (claim("Results are due on 16 January 2027.", kind="event", sources=(page(),)), "reported", "Not checked"),
        (claim("A sure shot after the results.", kind="report", sources=(page(),)), "dropped", "promises"),
    ],
)
def test_a_report_from_the_web_needs_a_page_that_says_so(said: Claim, state: str, why: str) -> None:
    found = check(said, ITEMS, DESKS)
    assert found.state == state and why in found.why
    assert not found.counts, "a report is not market data and never counts as an argument"


def checked(*claims: Claim) -> list[Claim]:
    return [check(replace(c, id=f"C{n}"), ITEMS, DESKS) for n, c in enumerate(claims, start=1)]


def test_the_same_observation_in_other_words_counts_once() -> None:
    down = {"direction": "down", "kind": "reading"}
    claims = checked(
        claim("The averages point down.", evidence=("E3",), **down),
        claim("The swings form a downtrend.", evidence=("E4",), **down),
        claim("Momentum is positive.", member="jarvis"),
        claim("RSI leans to buyers."),
    )
    # Two ways to measure one trend, and two readers of one RSI.
    assert [[c.id for c in g] for g in groups(claims, ITEMS)] == [["C1", "C2"], ["C3", "C4"]]
    count = balance(claims, ITEMS)
    assert (count["up"], count["down"], count["flat"]) == (1, 1, 0)
    assert "1 argument points up, 1 down" in count["text"] and "not a probability" in count["text"]


def test_facts_without_a_direction_are_kept_apart() -> None:
    claims = checked(
        claim("Yearly volatility is 20%.", direction="none", kind="fact", evidence=("E2",)),
        claim("ADX is 38.", direction="none", kind="fact", evidence=("E3",)),
        claim("Turning points were found.", direction="none", kind="fact", evidence=("E4",)),
    )
    assert len(groups(claims, ITEMS)) == 3
    assert balance(claims, ITEMS)["text"] == "No argument points up or down."


def test_dropped_claims_and_opinions_carry_no_weight() -> None:
    claims = checked(claim("RSI at 99 points up."), claim("I like it.", kind="opinion", evidence=()))
    assert balance(claims, ITEMS)["up"] == 0


def test_what_the_members_share_is_said_plainly() -> None:
    makers = {"jarvis": "OpenAI", "ultron": "Anthropic"}
    claims = checked(claim(), claim(member="jarvis"))
    both = overlap(claims, ITEMS, makers, ["jarvis", "ultron", "technical"], "RELIANCE.NS")
    assert both["repeated"] == [["C1", "C2"]] and both["separate"] == 1
    assert both["makers"] == ["Anthropic", "OpenAI"] and "share the same mistakes" in both["notes"][1]
    assert "RELIANCE.NS from Upstox" in both["notes"][0] and "weak support" in both["notes"][0]
    alone = overlap(claims[:1], ITEMS, makers, ["ultron"], "RELIANCE.NS")
    assert "Only one company's model" in alone["notes"][1]
    nobody = overlap([], ITEMS, makers, ["technical"], "RELIANCE.NS")
    assert nobody["notes"] == ["No AI model took part. Every claim is a calculation of this program."]


def test_opposite_readings_of_one_result_are_a_disagreement() -> None:
    claims = checked(
        claim(), claim("RSI at 61 is stretched.", member="jarvis", direction="down"), claim("No.", kind="opinion")
    )
    found = disagreements(claims, NAMES)
    assert found[0]["claims"] == ["C1", "C2", "C3"] and found[0]["about"] == "what E1 means"
    assert found[0]["text"] == "ULTRON read it as pointing up, JARVIS as pointing down."
    assert found[-1]["about"] == "the direction"
    assert disagreements(checked(claim(), claim(member="jarvis")), NAMES) == []
    # A third member who joins one side belongs to the same disagreement. One who weighs both sides alone makes none.
    more = checked(claim(), claim("Stretched.", member="jarvis", direction="down"),
                   claim("Falls.", member="optimus", direction="down"))  # fmt: skip
    assert [d["about"] for d in disagreements(more, NAMES)] == ["what E1 means", "the direction"]
    assert "JARVIS and OPTIMUS PRIME as pointing down" in disagreements(more, NAMES)[0]["text"]
    alone = checked(claim(member="jarvis"), claim("Stretched.", member="jarvis", direction="down"))
    assert [d["about"] for d in disagreements(alone, NAMES)] == ["the direction"]
