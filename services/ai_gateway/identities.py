"""The four identities of the AI council.

They are nicknames with a look and a job. The real maker and model stay visible everywhere, and an identity without a
key is shown as not set up. It is never played by another model under its name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Identity:
    id: str
    name: str
    #: The provider behind it, by its id in the gateway.
    provider: str
    product: str
    maker: str
    role: str
    does: str
    #: Where a person gets a key.
    key_page: str


IDENTITIES: tuple[Identity, ...] = (
    Identity(
        "jarvis", "JARVIS", "openai", "ChatGPT", "OpenAI", "Coordinator",
        "Looks at the whole picture, weighs the answers of the others, and writes the summary.",
        "https://platform.openai.com/api-keys",
    ),
    Identity(
        "ultron", "ULTRON", "anthropic", "Claude", "Anthropic", "Technical auditor",
        "Looks for faults: weak tests, numbers that do not fit together, and risks that nobody mentioned.",
        "https://platform.claude.com/settings/keys",
    ),
    Identity(
        "optimus", "OPTIMUS PRIME", "gemini", "Gemini", "Google", "Chart and picture analyst",
        "Reads a picture of the chart next to the figures and says what the shape adds.",
        "https://aistudio.google.com/apikey",
    ),
    Identity(
        "bumblebee", "BUMBLEBEE", "perplexity", "Perplexity", "Perplexity AI", "Web researcher",
        "Searches the web for current reports and events, and names the page behind each one.",
        "https://console.perplexity.ai/project/keys",
    ),
)  # fmt: skip

BY_PROVIDER = {i.provider: i for i in IDENTITIES}


def identity(identity_id: str) -> Identity:
    return next(i for i in IDENTITIES if i.id == identity_id)


def as_dict(item: Identity) -> dict[str, Any]:
    return {
        "id": item.id, "name": item.name, "provider": item.provider, "product": item.product, "maker": item.maker,
        "role": item.role, "does": item.does, "key_page": item.key_page,
    }  # fmt: skip
