"""Perplexity's Agent API: what is sent, how the pages and the bill are read, and which answers are refused.

The answers have the shape of the maker's documentation, read on 2026-12-29. No real call has been made.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from core.configuration.settings import Settings
from services.ai_gateway.catalog import FIRST_FOR, MODELS, find_model
from services.ai_gateway.contracts import AIProviderError, AIRequest, AITask, AIUnavailableError, RawReply
from services.ai_gateway.gateway import AIGateway
from services.ai_gateway.http_providers import PerplexityProvider
from tests.support.ai import FakeProvider, says
from tests.support.database import memory_database


class Found(BaseModel):
    text: str


ASK = AIRequest(AITask.RESEARCH, "Search.", "What happened at Reliance?", schema=Found, recency="week")
SONAR = "perplexity/sonar"


def page(number: Any, **changes: Any) -> dict[str, Any]:
    return {
        "id": number, "title": "Results", "url": f"https://www.example.com/{number}", "snippet": "Profit rose 9%.",
        "date": "2026-12-27", **changes,
    }  # fmt: skip


def answer(*pages: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "id": "resp_1", "object": "response", "status": "completed", "model": SONAR,
        "output": [
            {"type": "search_results", "queries": ["reliance results"], "results": list(pages)},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": '{"text": "Profit rose 9%."}'}]},
        ],
        "usage": {"input_tokens": 400, "output_tokens": 60, "input_tokens_details": {"cache_read_input_tokens": 100},
                  "cost": {"currency": "USD", "total_cost": 0.0123}},
        **changes,
    }  # fmt: skip


def provider(reply: Any, status: int = 200, **headers: str) -> tuple[PerplexityProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=reply, headers=headers)

    return PerplexityProvider("pplx-test", 5.0, httpx.Client(transport=httpx.MockTransport(handler))), seen


def ask(reply: Any, request: AIRequest = ASK) -> tuple[RawReply, dict[str, Any], httpx.Request]:
    sonar, seen = provider(reply)
    raw = sonar.complete(request, find_model("perplexity", SONAR), "medium")
    return raw, json.loads(seen[0].content), seen[0]


def test_a_question_is_sent_with_a_search_and_without_being_stored() -> None:
    raw, body, request = ask(answer(page(1), page(2, date=None)))
    assert request.url == "https://api.perplexity.ai/v1/agent"
    assert request.headers["authorization"] == "Bearer pplx-test"
    assert body["model"] == SONAR and body["store"] is False
    assert (body["instructions"], body["input"]) == ("Search.", "What happened at Reliance?")
    assert body["tools"] == [
        {"type": "web_search", "max_results": 8, "filters": {"search_recency_filter": "week"}}
    ]  # fmt: skip
    assert body["response_format"]["json_schema"]["schema"]["additionalProperties"] is False
    assert (raw.input_tokens, raw.output_tokens, raw.cached_tokens, raw.cost_usd) == (400, 60, 100, 0.0123)
    assert [(s.number, s.url, s.published) for s in raw.sources] == [
        (1, "https://www.example.com/1", "2026-12-27"), (2, "https://www.example.com/2", None),
    ]  # fmt: skip


def test_other_work_is_asked_without_a_search() -> None:
    _, body, _ = ask(answer(), AIRequest(AITask.EXPLAIN, "s", "p", schema=Found))
    assert "tools" not in body


def test_only_real_web_addresses_from_the_search_become_sources() -> None:
    raw, _, _ = ask(
        answer(
            page("one"), page(2, url="javascript:alert(1)"), page(3, url="https://"), page(4, title=None),
            page(4, title="A second page with the same number"),
        )
    )  # fmt: skip
    assert [(s.number, s.title) for s in raw.sources] == [(4, "www.example.com")]


def test_words_from_a_page_lose_their_hidden_characters() -> None:
    raw, _, _ = ask(answer(page(1, title="Results\u200b\n\n now", snippet="x" * 5_000)))
    assert raw.sources[0].title == "Results now" and len(raw.sources[0].snippet) == 1_200


@pytest.mark.parametrize(
    "change, kind",
    [
        ({"status": "incomplete"}, "cut_off"),
        ({"status": "failed"}, "invalid_answer"),
        ({"output": []}, "invalid_answer"),
    ],
)
def test_an_unfinished_answer_is_refused_and_its_tokens_are_counted(change: dict[str, Any], kind: str) -> None:
    sonar, _ = provider(answer(**change))
    with pytest.raises(AIProviderError) as failed:
        sonar.complete(ASK, find_model("perplexity", SONAR), "medium")
    assert failed.value.kind == kind and failed.value.output_tokens == 60


def test_a_full_quota_says_when_to_come_back() -> None:
    sonar, _ = provider({"error": {"message": "slow down"}}, 429, **{"retry-after": "12"})
    with pytest.raises(AIProviderError) as failed:
        sonar.complete(ASK, find_model("perplexity", SONAR), "medium")
    assert failed.value.kind == "rate_limit" and failed.value.retry_after == 12.0


# Who is asked for what ---------------------------------------------------------------------------------------


def test_only_the_provider_that_searches_is_asked_for_news() -> None:
    assert FIRST_FOR[AITask.RESEARCH] == ("perplexity",)
    searching = {m.provider for m in MODELS if m.web}
    assert searching == {"perplexity"}
    ai = AIGateway(Settings(), memory_database(), providers={"anthropic": FakeProvider("anthropic", says("{}"))})
    with pytest.raises(AIUnavailableError):
        ai.complete(ASK)


def test_a_searching_provider_alone_does_not_write_the_assistants_answers() -> None:
    sonar = FakeProvider("perplexity", says('{"text": "x"}', model=SONAR))
    ai = AIGateway(Settings(), memory_database(), providers={"perplexity": sonar})
    assert not ai.available
    assert ai.complete(ASK).provider == "perplexity"


def test_a_member_is_asked_itself_and_nobody_stands_in() -> None:
    first, second = FakeProvider("anthropic", says('{"text": "x"}')), FakeProvider("openai", says('{"text": "y"}'))
    ai = AIGateway(Settings(), memory_database(), providers={"anthropic": first, "openai": second})
    named = AIRequest(AITask.ANALYZE, "s", "p", schema=Found, provider="gemini")
    with pytest.raises(AIUnavailableError):
        ai.complete(named)
    assert first.calls == second.calls == []


def test_the_bill_of_the_provider_counts_and_the_worst_case_is_never_below_it() -> None:
    sonar, _ = provider(answer(page(1)))
    ai = AIGateway(Settings(), memory_database(), providers={"perplexity": sonar})
    worst = ai.worst_cost(ASK)
    reply = ai.complete(ASK)
    assert reply.cost_usd == pytest.approx(0.0123) and worst > reply.cost_usd
    assert ai.spent_today() == pytest.approx(0.0123)


def test_usage_is_shown_by_provider_and_day() -> None:
    db = memory_database()
    sonar, _ = provider(answer(page(1)))
    ai = AIGateway(Settings(), db, providers={"perplexity": sonar})
    ai.complete(ASK)
    report = ai.usage(None, 7)
    row = next(p for p in report["by_provider"] if p["id"] == "perplexity")
    assert (row["calls"], row["failed"], row["input_tokens"], row["output_tokens"]) == (1, 0, 400, 60)
    assert report["cost_usd"] == pytest.approx(0.0123)
