"""The models this application knows, with the prices their makers publish.

Prices change. ``price_checked_on`` says when each was read, and the page that shows the current one is linked.
A model that is not listed can still be chosen in the settings: it is then priced like the dearest listed model
of its provider, so that the daily budget is never understated.
"""

from __future__ import annotations

from dataclasses import replace

from services.ai_gateway.contracts import AITask, ModelSpec

_ANTHROPIC = "https://platform.claude.com/docs/en/about-claude/pricing"
_OPENAI = "https://developers.openai.com/api/docs/pricing"
_GEMINI = "https://ai.google.dev/gemini-api/docs/pricing"
_PERPLEXITY = "https://docs.perplexity.ai/docs/agent-api/models"
_READ = "2026-12-28"

MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("anthropic", "claude-opus-5-6", "Claude Opus 5.6", 4.0, 0.20, 20.0, True, _ANTHROPIC, _READ,
              notes="Anthropic keeps requests for 30 days for this model."),
    ModelSpec("anthropic", "claude-sonnet-5-6", "Claude Sonnet 5.6", 2.0, 0.10, 10.0, True, _ANTHROPIC, _READ),
    ModelSpec("anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", 0.10, 0.10, 0.50, True, _ANTHROPIC, _READ,
              long_prompt_tokens=100_000, long_input_price=0.50, long_output_price=2.50),
    ModelSpec("anthropic", "claude-fable-5-2", "Claude Fable 5.2", 8.0, 0.20, 40.0, True, _ANTHROPIC, _READ,
              notes="Used only when chosen in the settings."),
    ModelSpec("openai", "gpt-6.2-sol", "GPT-6.2 Sol", 2.0, 0.10, 10.0, True, _OPENAI, _READ),
    ModelSpec("openai", "gpt-6.3-astra", "GPT-6.3 Astra", 8.0, 0.40, 40.0, True, _OPENAI, _READ,
              notes="Used only when chosen in the settings."),
    ModelSpec("openai", "gpt-6.1-terra", "GPT-6.1 Terra", 1.0, 0.05, 5.0, True, _OPENAI, _READ),
    ModelSpec("openai", "gpt-6-luna", "GPT-6 Luna", 0.10, 0.01, 0.50, True, _OPENAI, _READ),
    # The higher prices that start on 1 January 2027 are used already, so the budget is not understated then.
    ModelSpec("gemini", "gemini-3.8-flash", "Gemini 3.8 Flash", 1.50, 1.50, 7.50, True, _GEMINI, "2026-10-28"),
    ModelSpec("gemini", "gemini-4-argon", "Gemini 4 Argon", 4.0, 4.0, 20.0, True, _GEMINI, "2026-10-28",
              notes="Used only when chosen in the settings."),
    ModelSpec("gemini", "gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite", 0.25, 0.25, 1.50, True, _GEMINI,
              "2026-10-28"),
    # Its own model, and not one of the "effort" levels: those run on OpenAI's models and would not be independent.
    # A search costs $0.0025, and up to eight are set aside for one question.
    ModelSpec("perplexity", "perplexity/sonar", "Perplexity Sonar", 0.25, 0.0625, 2.50, False, _PERPLEXITY,
              "2026-12-29", web=True, search_price=0.02),
)  # fmt: skip

#: The model of each provider for demanding work, and the one for short, simple work.
MAIN_MODEL = {
    "anthropic": "claude-opus-5-6", "openai": "gpt-6.2-sol", "gemini": "gemini-3.8-flash",
    "perplexity": "perplexity/sonar",
}  # fmt: skip
SMALL_MODEL = {
    "anthropic": "claude-haiku-5-5", "openai": "gpt-6-luna", "gemini": "gemini-3.1-flash-lite",
    "perplexity": "perplexity/sonar",
}  # fmt: skip

#: Who is asked first for what. It follows the strengths of the four identities: ChatGPT coordinates, Claude audits,
#: Gemini reads pictures, and Perplexity searches the web. A provider chosen in the settings goes before them.
_GENERAL = ("openai", "anthropic", "gemini", "ollama")
_AUDIT = ("anthropic", "openai", "gemini", "ollama")
_PICTURES = ("gemini", "anthropic", "openai", "ollama")
FIRST_FOR: dict[AITask, tuple[str, ...]] = {
    AITask.CLASSIFY: _GENERAL,
    AITask.PLAN: _GENERAL,
    AITask.EXPLAIN: _GENERAL,
    AITask.EXTRACT: _PICTURES,
    AITask.REVIEW: _AUDIT,
    AITask.VISION: _PICTURES,
    AITask.ANALYZE: _AUDIT,
    AITask.SYNTHESIZE: _GENERAL,
    AITask.RESEARCH: ("perplexity",),
}

#: Tasks that a small model does well. Everything else goes to the main one.
SIMPLE_TASKS = frozenset({AITask.CLASSIFY})

EFFORT = {
    AITask.CLASSIFY: "low",
    AITask.PLAN: "medium",
    AITask.EXPLAIN: "medium",
    AITask.EXTRACT: "low",
    AITask.REVIEW: "high",
    AITask.VISION: "medium",
    AITask.ANALYZE: "medium",
    AITask.SYNTHESIZE: "medium",
    AITask.RESEARCH: "low",
}

_BY_ID = {(m.provider, m.id): m for m in MODELS}


def find_model(provider: str, model_id: str) -> ModelSpec:
    known = _BY_ID.get((provider, model_id))
    if known is not None:
        return known
    if provider == "ollama":
        return ModelSpec("ollama", model_id, f"{model_id} on this computer", 0.0, 0.0, 0.0, True, "", "")
    # Perplexity also sells the other makers' models, so any price in the list is possible there.
    resells = provider == "perplexity"
    dearest = max((m for m in MODELS if resells or m.provider == provider), key=lambda m: m.output_price)
    own = _BY_ID[(provider, MAIN_MODEL[provider])]
    return replace(
        dearest, provider=provider, id=model_id, title=model_id, long_prompt_tokens=None, price_checked_on="",
        web=own.web, search_price=own.search_price,
        notes=f"Not in the price list, so it is budgeted at the price of {dearest.title}.",
    )  # fmt: skip


def model_for(provider: str, task: AITask, chosen: str | None) -> ModelSpec:
    """The operator's choice wins for every task."""
    if chosen:
        return find_model(provider, chosen)
    return find_model(provider, (SMALL_MODEL if task in SIMPLE_TASKS else MAIN_MODEL)[provider])
