# AI models and the council

The application works without any AI model. Its 130 agents are ordinary programs, and the assistant plans and writes
with fixed rules. Models can be added for three jobs:

- **Plan** which agents a question needs. A model can only name agents that exist; anything else is ignored.
- **Write** the answer in prose. The text is shown only if every number in it appears in the evidence and it makes no
  promise about the future. Otherwise the fixed-rule answer is shown, with the reason.
- **Sit in the council**, where up to four of them answer the same question separately and are checked.

A model cannot place an order, change a limit, or read a secret. It never receives a way to a broker.

## The four members of the council

The names are characters of this application. The page always shows the real product and model beside them.

| Member | Product | Part | What it gets | Interface |
|---|---|---|---|---|
| JARVIS | ChatGPT by OpenAI | Coordinator: weighs both sides and writes the summary | The question and the evidence list | Responses API, `store: false` |
| ULTRON | Claude by Anthropic | Technical auditor: weak tests, contradictions, risks nobody mentioned | The question and the evidence list | Messages API through the official SDK |
| OPTIMUS PRIME | Gemini by Google | Chart analyst: what the picture adds | The same, with a picture of the same bars | Generate Content API |
| BUMBLEBEE | Perplexity by Perplexity AI | Web researcher: reports and events, each with its page | The question and the instrument's name | Agent API, `perplexity/sonar` with web search |

An empty seat stays empty: no other model plays the member whose key is missing. Four desks of this program's own
agents (chart, statistics, market, risk) always take part and cost nothing, so a session works without any key.

Perplexity also offers "effort" presets that run on OpenAI's models. They are not used, because the fourth member
would then be a second voice of the first.

## What happens in a session

1. **Gather evidence.** Eighteen agents run on one instrument. Each result becomes a numbered piece of evidence.
2. **Ask each member separately.** Nobody sees another's answer.
3. **Put every answer into claims.** A claim has a kind, a direction, a certainty, and the evidence it rests on.
4. **Find repeated reasoning.** Claims about the same measure in the same direction count once, whoever made them.
5. **Find disagreement and gaps.**
6. **Check the claims** with fixed rules: does the evidence exist, are its numbers in it, does it point the same way,
   does it promise anything, was the web page really among the search results. A claim that fails is dropped and stays
   visible with the reason.
7. **Write the summary.** If a model writes it, every number in it must be in the material. If the check fails, or
   there is no model, fixed rules write it.
8. **Check any action with the risk layer.** The most a session can propose is a paper order that a person may place.

Three things the page says on purpose. A count of arguments is not a probability. Members that read the same prices
are not independent witnesses. Models learned from much of the same public text, so they can share a mistake. What a
web page says is a report, never a price: prices come only from the market data sources.

## Setting one up

| Provider | Variables | Where the key comes from |
|---|---|---|
| Anthropic | `APEX_ANTHROPIC_API_KEY` | <https://platform.claude.com/settings/keys> |
| OpenAI | `APEX_OPENAI_API_KEY` | <https://platform.openai.com/api-keys> |
| Google Gemini | `APEX_GEMINI_API_KEY` | <https://aistudio.google.com/apikey> |
| Perplexity | `APEX_PERPLEXITY_API_KEY` | <https://console.perplexity.ai/project/keys> |
| Ollama | `APEX_AI_PRIMARY_PROVIDER=ollama`, `APEX_OLLAMA_BASE_URL`, `APEX_OLLAMA_MODEL` | None. It runs on your computer at no cost |

Put the line into the settings file and start the application again. Never paste a key into a page or a chat. The
server only uses keys given to it in these variables. It does not pick up a sign-in from another tool on your
computer, so it cannot spend money you did not set aside for it. A consumer chat subscription (claude.ai, ChatGPT,
Gemini, Perplexity Pro) is not an API key and is billed separately.

**A model on your own computer** costs nothing for each question but needs memory and patience. The default,
`llama3.2:3b`, is a small one. The application asks it one question at a time, because two answers at once need more
memory and both are slow. Without a graphics card its answers take long. If that is too slow, leave it out: the
application's own rules need no model.

For planning and writing, each kind of work has its own order of providers, and `APEX_AI_PRIMARY_PROVIDER` puts one
in front. The others with a key are fallbacks. Perplexity is asked only for web research.

## Private details

Before anything leaves this computer for a paid provider, addresses, phone numbers, long account numbers, and text
that looks like a key or password are taken out of it. The members get the evidence about an instrument. They do not
get your positions, your balance, or who you are. Every maker states its own rules for what it keeps, so read them
before you add a key.

## Cost and failures

- `APEX_AI_DAILY_BUDGET_USD` (default 5) caps what paid models may spend in a UTC day, and
  `APEX_COUNCIL_MAX_COST_USD` (default 0.5) caps one session. The worst possible cost of a call is set aside before it
  is made, so calls at the same moment cannot overspend together.
- Identical requests are answered from memory for 10 minutes.
- A provider that is busy is tried again after the wait it asks for. One that fails three times in a row is left alone
  for a minute. A member that fails is shown as failed, and the session goes on without it.
- `GET /api/v1/ai/status` shows each provider's state and models. `GET /api/v1/ai/usage` shows calls, failures, usual
  time, and cost.

Prices in the model list (`services/ai_gateway/catalog.py`) carry the date they were read and a link to the maker's
page. A model that is not listed is budgeted at the price of that provider's dearest listed model.

## What has been checked

The five adapters are tested against the request and response shapes in each provider's documentation, and the council
is tested with scripted members. **No call to a real model has been made from this project**, because no key was
available. So answers, speed, and cost with real models are unverified until you add a key.
