# AI models

The application works without any AI model. Its 130 agents are ordinary programs, and the assistant plans and writes
with fixed rules. A model, if you set one up, does two things:

- **Plans** which agents a question needs. It can only name agents that exist; anything else is ignored.
- **Writes** the answer in prose. The text is shown only if every number in it appears in the evidence the agents
  produced and it makes no promise about the future. Otherwise the fixed-rule answer is shown, with the reason.

A model cannot place an order, change a limit, or read a secret.

## Setting one up

| Provider | Variables | Notes |
|---|---|---|
| Anthropic | `JARVIS_ANTHROPIC_API_KEY` | Uses the official SDK. Default model `claude-opus-5-6`, `claude-haiku-5-5` for simple sorting. |
| OpenAI | `JARVIS_OPENAI_API_KEY` | Responses API, with `store: false`. |
| Google Gemini | `JARVIS_GEMINI_API_KEY` | Generate Content API. |
| Ollama | `JARVIS_AI_PRIMARY_PROVIDER=ollama`, `JARVIS_OLLAMA_BASE_URL`, `JARVIS_OLLAMA_MODEL` | Runs on your computer at no cost. |

Set `JARVIS_AI_PRIMARY_PROVIDER` to choose which is tried first. The others with a key are fallbacks, in the order
Anthropic, OpenAI, Gemini, Ollama.

The server only uses keys given to it in these variables. It does not pick up a sign-in from another tool on your
computer, so it cannot spend money you did not set aside for it. A consumer chat subscription (claude.ai, ChatGPT,
Gemini) is not an API key and is billed separately.

## Cost control

- `JARVIS_AI_DAILY_BUDGET_USD` (default 5) caps what paid models may spend in a UTC day. The worst possible cost of a
  call is set aside before it is made, so calls at the same moment cannot overspend together.
- Identical requests are answered from memory for 10 minutes.
- A provider that fails three times in a row is left alone for a minute.
- `GET /api/v1/ai/status` shows each provider's state, the models, and what was spent today.

Prices in the model list (`services/ai_gateway/catalog.py`) carry the date they were read and a link to the maker's
page. A model that is not listed is budgeted at the price of that provider's dearest listed model.

## What has been checked

The four adapters are tested against the request and response shapes in each provider's documentation. No call to a
real model has been made from this project, because no key was available. So planning and writing with a real model
is **unverified**, and so are latency and cost in practice.
