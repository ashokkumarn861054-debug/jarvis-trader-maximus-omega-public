# Development

## Set up

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
npm install -g playwright@1.63.0 && playwright install chromium    # for the browser tests
```

## Everyday commands

```bash
python -m apps.api                        # run the application
ruff format . && ruff check .             # format and lint
mypy core services adapters infrastructure apps scripts
pytest                                    # all tests
python scripts/security_scan.py           # tracked secrets and safety locks
python scripts/live_smoke_test.py         # start a real server and use it
python scripts/build_reference.py         # rewrite API.md, DATABASE.md, MARKETS.md
pytest tests/agents --junitxml=agents.xml && python scripts/build_agent_registry.py agents.xml
```

## Layout and style

[ARCHITECTURE.md](ARCHITECTURE.md) describes the folders. Code is typed, lines are at most 120 characters, and a
change comes with a test that would fail without it. Errors a person can act on raise the classes in
`core/exceptions`, with a sentence that says what to do.

## Database changes

Add a migration in `infrastructure/migrations/versions`, then check both directions:

```bash
alembic upgrade head && alembic downgrade base && alembic upgrade head
```

## Dependencies

`pyproject.toml` lists what is needed; the exact tested versions are in `requirements.txt` and
`requirements-dev.txt`, made with [uv](https://docs.astral.sh/uv/):

```bash
uv pip compile pyproject.toml --extra ml --extra mcp --universal --python-version 3.11 --generate-hashes -o requirements.txt
uv pip compile --group companion --universal --python-version 3.11 -c requirements.txt --generate-hashes -o requirements-companion.txt
uv pip compile pyproject.toml --extra ml --extra mcp --extra dev --group companion --universal --python-version 3.11 -c requirements.txt --generate-hashes -o requirements-dev.txt
```

## Adding an agent

Agents live in `services/agents/divisions`. Each declares its data needs, outputs, limits, and time limit with the
`agent` decorator. Add a behaviour test in `tests/agents`, then rebuild the registry. An agent without a passing
behaviour, contract, and no-data test is listed as unverified.

## Adding a price source

Subclass `MarketDataProvider` in `services/market_data/providers`, state its capabilities and terms, restrict it to
its own host, and add contract tests with recorded responses. Read the source's terms first: some forbid automated
collection.
