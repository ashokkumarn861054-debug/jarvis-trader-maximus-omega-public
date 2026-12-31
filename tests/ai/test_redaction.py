"""Personal details and keys leave the text before it goes to a model on somebody else's computer."""

from __future__ import annotations

import pytest

from core.configuration.settings import Settings
from services.ai_gateway.contracts import AIRequest, AITask
from services.ai_gateway.gateway import AIGateway
from services.ai_gateway.redaction import redact
from tests.support.ai import FakeProvider, says
from tests.support.database import memory_database


@pytest.mark.parametrize(
    "text, shows",
    [
        ("Write to me@example.test about TCS", "Write to [email address removed] about TCS"),
        ("My PAN is ABCDE1234F.", "My PAN is [tax number removed]."),
        ("Use pplx-abcdefghijklmnop please", "Use [key removed] please"),
        ("Session ask_0123456789abcdef", "Session [record number removed]"),
        ("Authorization: Bearer abcdef.ghijkl-mnop", "Authorization: [token removed]"),
        ("Call +91 98765 43210 now", "Call [phone number removed] now"),
        ("Demat 1208160001234567 holds Reliance", "Demat [account or phone number removed] holds Reliance"),
        ("password: hunter2 and buy", "[secret removed] and buy"),
        ("Aadhaar 1234 5678 9012", "Aadhaar [identity number removed]"),
    ],
)
def test_what_a_person_types_loses_its_private_parts(text: str, shows: str) -> None:
    assert redact(text, typed=True) == (shows, 1)


@pytest.mark.parametrize(
    "text",
    [
        "Reliance closed at 1,221.40 on 2026-12-29 with a volume of 19261783721.",
        "Is NIFTY 24500 CE a good idea at 112.5?",
        "BTCUSD moved from 104250.5 to 98,400 in 14 days.",
    ],
)
def test_prices_dates_and_volumes_stay(text: str) -> None:
    assert redact(text) == (text, 0)


def test_a_paid_provider_gets_the_cleaned_text_and_a_model_on_this_computer_the_original() -> None:
    asked = AIRequest(AITask.EXPLAIN, "s", "Mail me@example.test")
    far, near = FakeProvider("anthropic", says("ok")), FakeProvider("ollama", says("ok", model="llama3.2:3b"))
    near.paid = False
    reply = AIGateway(Settings(), memory_database(), providers={"anthropic": far}).complete(asked)
    assert far.calls[0].prompt == "Mail [email address removed]" and reply.removed == 1
    reply = AIGateway(
        Settings(ai_primary_provider="ollama"), memory_database(), providers={"ollama": near}
    ).complete(asked)  # fmt: skip
    assert near.calls[0].prompt == "Mail me@example.test" and reply.removed == 0
