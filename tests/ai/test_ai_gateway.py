"""The AI gateway: request shapes, budget, fallback, recovery, caching, and structured answers.

The providers answer from recorded shapes through a mock transport. That proves how requests are built and how
answers are read. It does not prove a live connection, which needs a real key.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from pydantic import BaseModel, Field
from sqlalchemy import select

from core.configuration.settings import Settings
from infrastructure.database.models import AIUsageRecord
from infrastructure.database.session import DatabaseManager
from services.ai_gateway.anthropic_provider import AnthropicProvider
from services.ai_gateway.catalog import MODELS, find_model, model_for
from services.ai_gateway.contracts import (
    AIImage,
    AIProviderError,
    AIRequest,
    AITask,
    AIUnavailableError,
    RawReply,
)
from services.ai_gateway.gateway import AIGateway
from services.ai_gateway.http_providers import GeminiProvider, OllamaProvider, OpenAIProvider, strict_schema
from services.ai_gateway.verification import problems_in, unsupported_numbers
from tests.support.ai import FakeProvider, Time, fails, says
from tests.support.database import memory_database


class Answer(BaseModel):
    summary: str = Field(min_length=1, max_length=200)
    score: float = Field(ge=-1, le=1)
    note: str | None = None


ASK = AIRequest(AITask.EXPLAIN, "You explain.", "Explain RELIANCE.NS.", schema=Answer)
GOOD = json.dumps({"summary": "Up", "score": 0.4, "note": None})


def answers(
    text: str = GOOD, tokens: tuple[int, int] = (1_000, 500), model: str = ""
) -> Callable[[AIRequest], RawReply]:
    return says(text, tokens, model or "claude-opus-5-6")


@pytest.fixture
def db() -> DatabaseManager:
    return memory_database()


def gateway(db: DatabaseManager, *providers: FakeProvider, time: Time | None = None, **settings: Any) -> AIGateway:
    time = time or Time()
    return AIGateway(
        Settings(**{"ai_primary_provider": "anthropic", **settings}), db, providers={p.id: p for p in providers},
        clock=lambda: time.now, monotonic=lambda: time.seconds,
    )  # fmt: skip


def usage(db: DatabaseManager) -> list[AIUsageRecord]:
    with db.read_session() as session:
        return list(session.execute(select(AIUsageRecord).order_by(AIUsageRecord.created_at)).scalars())


# What the gateway decides ------------------------------------------------------------------------------------


def test_an_answer_is_checked_priced_and_recorded(db: DatabaseManager) -> None:
    ai = gateway(db, FakeProvider("anthropic", answers()))
    reply = ai.complete(ASK)
    assert isinstance(reply.data, Answer) and reply.data.score == 0.4
    # Claude Opus 5.6: 1,000 tokens in at $4 and 500 out at $20 per million.
    assert reply.cost_usd == pytest.approx(0.014)
    row = usage(db)[0]
    assert (row.status, row.provider, row.model, row.input_tokens, row.output_tokens) == (
        "ok", "anthropic", "claude-opus-5-6", 1_000, 500,
    )  # fmt: skip
    assert ai.spent_today() == pytest.approx(0.014)


def test_the_next_provider_answers_when_the_first_fails(db: DatabaseManager) -> None:
    first, second = FakeProvider("anthropic", fails("server")), FakeProvider("openai", answers(model="gpt-6.2-sol"))
    reply = gateway(db, first, second).complete(ASK)
    assert reply.provider == "openai" and len(first.calls) == 1
    assert [r.status for r in usage(db)] == ["server", "ok"]


def test_the_preferred_provider_goes_first(db: DatabaseManager) -> None:
    ai = gateway(
        db, FakeProvider("anthropic", answers()), FakeProvider("gemini", answers()), ai_primary_provider="gemini"
    )
    assert [m.provider for m in ai.route(AITask.REVIEW).models] == ["gemini", "anthropic"]


def test_simple_work_goes_to_a_small_model_and_the_operators_choice_wins() -> None:
    assert model_for("anthropic", AITask.CLASSIFY, None).id == "claude-haiku-5-5"
    assert model_for("anthropic", AITask.REVIEW, None).id == "claude-opus-5-6"
    assert model_for("anthropic", AITask.CLASSIFY, "claude-sonnet-5-6").id == "claude-sonnet-5-6"


def test_an_unlisted_model_is_budgeted_at_the_dearest_known_price() -> None:
    unknown = find_model("openai", "gpt-9-new")
    assert unknown.output_price == max(m.output_price for m in MODELS if m.provider == "openai")
    assert "Not in the price list" in unknown.notes


def test_a_failing_provider_is_paused_and_then_tried_again(db: DatabaseManager) -> None:
    """The old gateway blocked a provider for good after three failures."""
    time = Time()
    broken = FakeProvider("anthropic", fails("timeout"))
    ai = gateway(db, broken, time=time)
    for _ in range(4):
        with pytest.raises(AIUnavailableError):
            ai.complete(ASK)
    assert len(broken.calls) == 3, "the fourth question must not reach a paused provider"
    assert ai.status()["providers"][0]["status"] == "paused"
    broken._act = answers()
    time.forward(61)
    assert ai.complete(ASK).provider == "anthropic"
    assert ai.status()["providers"][0]["status"] == "connected"


def test_an_adapter_that_breaks_does_not_take_the_question_with_it(db: DatabaseManager) -> None:
    def breaks(request: AIRequest) -> RawReply:
        raise KeyError("output")

    broken, good = FakeProvider("anthropic", breaks), FakeProvider("openai", says("A plain answer."))
    ai = gateway(db, broken, good)
    for number in range(4):
        assert ai.complete(AIRequest(AITask.EXPLAIN, "s", f"question {number}")).provider == "openai"
    # After three faults in a row it is left alone, like a provider that is down.
    assert len(broken.calls) == 3
    assert {r.status for r in usage(db) if r.provider == "anthropic"} == {"adapter"}


def test_refusals_do_not_pause_a_provider(db: DatabaseManager) -> None:
    refusing = FakeProvider("anthropic", fails("refused"))
    ai = gateway(db, refusing)
    for _ in range(5):
        with pytest.raises(AIUnavailableError):
            ai.complete(ASK)
    assert len(refusing.calls) == 5


def test_the_daily_budget_stops_calls_and_starts_again_the_next_day(db: DatabaseManager) -> None:
    time = Time()
    provider = FakeProvider("anthropic", answers(tokens=(100_000, 20_000)))  # $0.80 a call
    ai = gateway(db, provider, time=time, ai_daily_budget_usd=1.0)
    ai.complete(ASK)
    with pytest.raises(AIUnavailableError) as refused:
        ai.complete(AIRequest(AITask.EXPLAIN, "You explain.", "Another question."))
    assert "budget" in refused.value.attempts[0]["outcome"].lower()
    assert len(provider.calls) == 1
    time.forward(24 * 3600)
    ai.complete(AIRequest(AITask.EXPLAIN, "You explain.", "Another question."))
    assert len(provider.calls) == 2


def test_calls_at_the_same_time_cannot_overspend_together(db: DatabaseManager) -> None:
    ai = gateway(db, FakeProvider("anthropic", answers()), ai_daily_budget_usd=0.5)
    inner: list[str] = []

    def ask_again(request: AIRequest) -> RawReply:
        # A second question while the first is still running.
        try:
            ai.complete(AIRequest(AITask.EXPLAIN, "s", "second", max_output_tokens=16_000))
        except AIUnavailableError as exc:
            inner.append(exc.attempts[0]["outcome"])
        return answers()(request)

    ai._providers["anthropic"]._act = ask_again  # type: ignore[attr-defined]
    ai.complete(ASK)
    assert inner and "budget" in inner[0].lower()


def test_a_free_local_model_is_not_stopped_by_the_budget(db: DatabaseManager) -> None:
    local = FakeProvider("ollama", answers(model="llama3.2:3b"))
    local.paid = False
    ai = gateway(db, local, ai_primary_provider="ollama", ai_daily_budget_usd=0.0)
    assert ai.complete(ASK).cost_usd == 0.0


def test_two_instruments_never_share_a_cached_answer(db: DatabaseManager) -> None:
    """Defect 7 of the audit: the old cache compared letter counts, so similar questions shared one answer."""
    provider = FakeProvider(
        "anthropic",
        lambda r: RawReply(json.dumps({"summary": r.prompt, "score": 0, "note": None}), "claude-opus-5-6", 10, 10),
    )
    ai = gateway(db, provider)
    questions = [
        AIRequest(AITask.EXPLAIN, "You explain.", f"Explain {name}.", schema=Answer)
        for name in ("EUR_USD", "USD_EUR", "EUR_USD ")
    ]
    texts = [ai.complete(q).data.summary for q in questions]  # type: ignore[union-attr]
    assert texts == [q.prompt for q in questions]
    again = ai.complete(questions[0])
    assert again.from_cache and again.cost_usd == 0.0 and len(provider.calls) == 3


def test_users_never_share_a_cached_answer_and_the_cache_expires(db: DatabaseManager) -> None:
    time = Time()
    provider = FakeProvider("anthropic", answers())
    ai = gateway(db, provider, time=time)
    from tests.support.database import add_user

    for user in ("a", "b"):
        add_user(db, user)
        ai.complete(AIRequest(AITask.EXPLAIN, "s", "p", user_id=user))
    assert len(provider.calls) == 2
    time.forward(601)
    ai.complete(AIRequest(AITask.EXPLAIN, "s", "p", user_id="a"))
    assert len(provider.calls) == 3


def test_an_answer_of_the_wrong_form_is_refused_but_still_paid_for(db: DatabaseManager) -> None:
    ai = gateway(db, FakeProvider("anthropic", answers(text='{"summary": "x", "score": 7}')))
    with pytest.raises(AIUnavailableError) as refused:
        ai.complete(ASK)
    assert "required form" in refused.value.attempts[0]["outcome"]
    assert usage(db)[0].status == "invalid_answer" and usage(db)[0].cost_usd == pytest.approx(0.014)


def test_without_any_key_the_gateway_says_so(db: DatabaseManager) -> None:
    ai = AIGateway(Settings(), db)
    assert not ai.available
    with pytest.raises(AIUnavailableError, match="No AI model is set up"):
        ai.complete(ASK)
    status = ai.status()
    assert status["mode"] == "rules"
    assert {p["status"] for p in status["providers"]} == {"not_configured"}


def test_a_key_alone_is_never_reported_as_connected(db: DatabaseManager) -> None:
    ai = AIGateway(Settings(anthropic_api_key="sk-test"), db)
    assert ai.status()["providers"][0]["status"] == "not_tested"
    assert "sk-test" not in json.dumps(ai.status())


def test_a_model_that_cannot_see_is_not_sent_a_picture(db: DatabaseManager, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from services.ai_gateway import gateway as module

    monkeypatch.setattr(
        module, "model_for", lambda *a: replace(find_model("anthropic", "claude-opus-5-6"), vision=False)
    )
    provider = FakeProvider("anthropic", answers())
    with pytest.raises(AIUnavailableError):
        gateway(db, provider).complete(AIRequest(AITask.VISION, "s", "p", images=(AIImage("image/png", b"x"),)))
    assert provider.calls == []


# What each provider is sent, and how its answers are read ----------------------------------------------------


def claude(handler: Callable[[httpx2.Request], httpx2.Response]) -> AnthropicProvider:
    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicProvider("sk-ant-test", 5.0, http_client=client)


def claude_answer(**changes: Any) -> dict[str, Any]:
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": GOOD}],
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 90, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 0,
                  "output_tokens": 40},
        **changes,
    }  # fmt: skip


def test_claude_request_and_answer() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=claude_answer())

    asked = AIRequest(AITask.VISION, "System text", "Question", schema=Answer, images=(AIImage("image/png", b"PNG"),))
    raw = claude(handler).complete(asked, find_model("anthropic", "claude-opus-5-6"), "medium")
    body = json.loads(seen[0].content)
    assert (raw.text, raw.input_tokens, raw.output_tokens, raw.cached_tokens) == (GOOD, 100, 40, 10)
    assert body["system"] == "System text" and body["model"] == "claude-opus-5-6"
    assert body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in seen[0].headers["anthropic-beta"]
    assert [part["type"] for part in body["messages"][0]["content"]] == ["image", "text"]
    # These settings are refused by the current Claude models.
    assert not {"temperature", "top_p", "top_k", "tool_choice", "thinking"} & set(body)


def test_claude_haiku_is_asked_without_a_fallback() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=claude_answer(model="claude-haiku-5-5"))

    claude(handler).complete(ASK, find_model("anthropic", "claude-haiku-5-5"), "low")
    assert "fallbacks" not in json.loads(seen[0].content) and "anthropic-beta" not in seen[0].headers


@pytest.mark.parametrize(
    "stop_reason, kind",
    [("refusal", "refused"), ("max_tokens", "cut_off"), ("schema_enforcement_failed", "invalid_answer"),
     ("model_context_window_exceeded", "cut_off")],
)  # fmt: skip
def test_claude_answers_that_must_not_be_used(stop_reason: str, kind: str) -> None:
    provider = claude(lambda r: httpx2.Response(200, json=claude_answer(stop_reason=stop_reason)))
    with pytest.raises(AIProviderError) as failed:
        provider.complete(ASK, find_model("anthropic", "claude-opus-5-6"), "medium")
    assert failed.value.kind == kind and failed.value.output_tokens == 40


@pytest.mark.parametrize("status, kind", [(401, "auth"), (403, "auth"), (404, "bad_request"), (400, "bad_request")])
def test_claude_errors_are_told_apart(status: int, kind: str) -> None:
    body = {"type": "error", "error": {"type": "x", "message": "secret question text"}}
    with pytest.raises(AIProviderError) as failed:
        claude(lambda r: httpx2.Response(status, json=body)).complete(
            ASK, find_model("anthropic", "claude-opus-5-6"), "medium"
        )
    assert failed.value.kind == kind and "secret question text" not in failed.value.message


def http_client(
    answer: Any, status: int = 200, headers: dict[str, str] | None = None
) -> tuple[httpx.Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=answer, headers=headers)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_openai_request_and_answer() -> None:
    client, seen = http_client(
        {
            "status": "completed", "model": "gpt-6.2-sol-2026-11-01",
            "output": [{"type": "reasoning", "summary": []},
                       {"type": "message", "content": [{"type": "output_text", "text": GOOD}]}],
            "usage": {"input_tokens": 120, "input_tokens_details": {"cached_tokens": 20}, "output_tokens": 30},
        }
    )  # fmt: skip
    asked = AIRequest(AITask.VISION, "System", "Question", schema=Answer, images=(AIImage("image/jpeg", b"J"),))
    raw = OpenAIProvider("sk-o", 5.0, client).complete(asked, find_model("openai", "gpt-6.2-sol"), "low")
    body = json.loads(seen[0].content)
    assert (raw.text, raw.input_tokens, raw.cached_tokens, raw.output_tokens) == (GOOD, 120, 20, 30)
    assert seen[0].url == "https://api.openai.com/v1/responses" and seen[0].headers["authorization"] == "Bearer sk-o"
    assert body["text"]["format"]["strict"] is True and body["store"] is False
    assert set(body["text"]["format"]["schema"]["required"]) == {"summary", "score", "note"}
    assert body["input"][0]["content"][0]["image_url"].startswith("data:image/jpeg;base64,")


def test_openai_refusals_and_cut_off_answers() -> None:
    refusal = {
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "No"}]}],
    }
    cut = {"status": "incomplete", "output": [{"type": "message", "content": [{"type": "output_text", "text": "{"}]}]}
    for answer, kind in ((refusal, "refused"), (cut, "cut_off")):
        client, _ = http_client(answer)
        with pytest.raises(AIProviderError) as failed:
            OpenAIProvider("k", 5.0, client).complete(ASK, find_model("openai", "gpt-6.2-sol"), "low")
        assert failed.value.kind == kind


def test_gemini_request_and_answer() -> None:
    client, seen = http_client(
        {
            "candidates": [{"content": {"parts": [{"text": "thinking", "thought": True}, {"text": GOOD}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 20, "thoughtsTokenCount": 15},
        }
    )  # fmt: skip
    raw = GeminiProvider("g-key", 5.0, client).complete(ASK, find_model("gemini", "gemini-3.8-flash"), "medium")
    body = json.loads(seen[0].content)
    assert (raw.text, raw.input_tokens, raw.output_tokens) == (GOOD, 50, 35), "thinking is billed as output"
    assert seen[0].headers["x-goog-api-key"] == "g-key" and "g-key" not in str(seen[0].url)
    assert body["generationConfig"]["responseMimeType"] == "application/json"


@pytest.mark.parametrize(
    "answer, kind",
    [({"candidates": [{"content": {"parts": [{"text": "{"}]}, "finishReason": "MAX_TOKENS"}]}, "cut_off"),
     ({"candidates": [{"finishReason": "SAFETY"}]}, "refused"),
     ({"promptFeedback": {"blockReason": "SAFETY"}}, "refused")],
)  # fmt: skip
def test_gemini_answers_that_must_not_be_used(answer: dict[str, Any], kind: str) -> None:
    client, _ = http_client(answer)
    with pytest.raises(AIProviderError) as failed:
        GeminiProvider("g", 5.0, client).complete(ASK, find_model("gemini", "gemini-3.8-flash"), "medium")
    assert failed.value.kind == kind


def test_ollama_request_and_answer() -> None:
    client, seen = http_client(
        {"message": {"role": "assistant", "content": GOOD}, "done": True, "done_reason": "stop",
         "prompt_eval_count": 30, "eval_count": 12}
    )  # fmt: skip
    provider = OllamaProvider("http://127.0.0.1:11434/", 5.0, enabled=True, client=client)
    raw = provider.complete(ASK, find_model("ollama", "llama3.2:3b"), "medium")
    body = json.loads(seen[0].content)
    assert (raw.text, raw.input_tokens, raw.output_tokens) == (GOOD, 30, 12)
    assert str(seen[0].url) == "http://127.0.0.1:11434/api/chat"
    assert body["stream"] is False and body["format"]["properties"]["score"] and body["options"]["num_ctx"] == 16_384


def test_a_local_model_gets_one_question_at_a_time() -> None:
    inside, most, finish = [0], [0], threading.Event()

    def answer(request: httpx.Request) -> httpx.Response:
        inside[0] += 1
        most[0] = max(most[0], inside[0])
        finish.wait(5)
        inside[0] -= 1
        return httpx.Response(200, json={"message": {"content": GOOD}, "done_reason": "stop"})

    client = httpx.Client(transport=httpx.MockTransport(answer))
    model = find_model("ollama", "llama3.2:3b")
    patient = OllamaProvider("http://127.0.0.1:11434", 10.0, enabled=True, client=client)
    with ThreadPoolExecutor(3) as people:
        answers = [people.submit(patient.complete, ASK, model, "medium") for _ in range(3)]
        time.sleep(0.2)
        finish.set()
        assert [a.result().text for a in answers] == [GOOD] * 3
    assert most[0] == 1, "two answers at once need twice the memory"

    finish.clear()
    hurried = OllamaProvider("http://127.0.0.1:11434", 0.1, enabled=True, client=client)
    with ThreadPoolExecutor(1) as people:
        first = people.submit(hurried.complete, ASK, model, "medium")
        while not inside[0]:
            time.sleep(0.01)
        with pytest.raises(AIProviderError, match="still busy") as refused:
            hurried.complete(ASK, model, "medium")
        finish.set()
        assert refused.value.kind == "timeout" and first.result().text == GOOD


@pytest.mark.parametrize("status, kind", [(401, "auth"), (429, "rate_limit"), (500, "server"), (422, "bad_request")])
def test_http_errors_are_told_apart(status: int, kind: str) -> None:
    client, _ = http_client({"error": "echo of the question"}, status, {"retry-after": "7"})
    with pytest.raises(AIProviderError) as failed:
        OpenAIProvider("k", 5.0, client).complete(ASK, find_model("openai", "gpt-6.2-sol"), "low")
    assert failed.value.kind == kind and "echo" not in failed.value.message
    assert failed.value.retry_after == (7.0 if status == 429 else None)


def test_strict_schemas_close_every_object_and_drop_unsupported_rules() -> None:
    class Inner(BaseModel):
        pattern: str = Field(default="x", min_length=1)

    class Outer(BaseModel):
        items: list[Inner] = Field(max_length=3)

    schema = strict_schema(Outer)
    inner = schema["$defs"]["Inner"]
    assert schema["additionalProperties"] is False and inner["additionalProperties"] is False
    assert inner["required"] == ["pattern"], "a field that is called like a rule must survive"
    assert "maxItems" not in json.dumps(schema) and "minLength" not in json.dumps(schema)


# Checking the text -------------------------------------------------------------------------------------------

EVIDENCE = {"price": 1230.4, "rsi": 61.27, "share": 0.0234, "note": "Support at 1,198.50 on 2026-12-24"}


@pytest.mark.parametrize(
    "text",
    ["The price is 1,230.40 and RSI is 61.3.", "That is 2.3% of the account.", "Two of 3 signals agree.",
     "Support sits near 1198.5 as of 2026-12-24 15:30.", "It moved −2.34%."],
)  # fmt: skip
def test_supported_text_passes(text: str) -> None:
    assert problems_in(text, EVIDENCE) == []


def test_invented_numbers_and_promises_are_found() -> None:
    assert unsupported_numbers("The target is 1,410.", EVIDENCE) == [1410.0]
    assert "numbers that are not in the evidence" in problems_in("RSI is 71.3.", EVIDENCE)[0]
    for promise in ("A guaranteed profit.", "This is risk-free.", "It will definitely rise.", "A sure-shot trade."):
        assert "promises an outcome" in problems_in(promise, EVIDENCE)[0]
