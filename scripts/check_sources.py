"""Ask every outside source for real, and say what came back. This is test level L3: live, and reading only.

    python scripts/check_sources.py                  # sources without a key, and those whose key is in your settings
    python scripts/check_sources.py --json out.json

It uses the application's own adapters and checks, with an empty database in a temporary folder. It places no order,
signs in nowhere, and asks no AI model, because those act on an account or cost money: test them on the pages Brokers
and AI council. Twelve Data and Alpha Vantage count each question towards the free limit of the day.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.configuration.envfile import environment  # noqa: E402
from core.configuration.settings import APP_VERSION, Settings  # noqa: E402
from core.exceptions import ApexError  # noqa: E402
from infrastructure.database.migrate import upgrade_database  # noqa: E402
from infrastructure.database.session import DatabaseManager  # noqa: E402
from services.market_data.providers.base import MarketDataProvider  # noqa: E402
from services.market_data.service import MarketDataService, build_providers  # noqa: E402
from services.market_data.streaming import PriceStream  # noqa: E402
from services.news.desk import NewsDesk  # noqa: E402
from services.news.sources import SOURCES  # noqa: E402

ANSWERED, FAILED, NOT_SET_UP = "answered", "FAILED", "not set up"
#: What each price source is asked for.
SYMBOLS = {
    "binance": ("BTCUSDT", "ETHUSDT"), "kraken": ("BTCUSD", "ETHUSD"), "coinbase": ("BTCUSD", "ETHUSD"),
    "ecb": ("EURUSD", "USDINR"), "upstox": ("RELIANCE.NS", "TCS.NS"), "twelve_data": ("AAPL",),
    "alpha_vantage": ("IBM",),
}  # fmt: skip
#: Exchanges that quote the same thing. A price further away than this says that something is read wrongly.
SAME = (("kraken", "coinbase"), 0.01)
BARS, STREAM_SECONDS = 60, 6.0


@dataclass(frozen=True)
class Row:
    kind: str
    source: str
    state: str
    found: str
    milliseconds: int | None = None


def _timed(kind: str, name: str, ask: Callable[[], str]) -> Row:
    began = time.perf_counter()
    try:
        state, found = ANSWERED, ask()
    except ApexError as exc:
        state, found = FAILED, exc.message
    except Exception as exc:  # A source that answers in an unknown form must not stop the other checks.
        state, found = FAILED, f"{type(exc).__name__}: {exc}"[:200]
    return Row(kind, name, state, found, round((time.perf_counter() - began) * 1000.0))


def _prices(provider: MarketDataProvider, db: DatabaseManager, seen: dict[tuple[str, str], float]) -> list[Row]:
    if not provider.configured():
        return [Row("prices", provider.title, NOT_SET_UP, provider.not_configured_reason())]
    service = MarketDataService([provider], db=db)

    def ask(symbol: str) -> str:
        bars = service.get_candles(symbol, "1d", BARS)
        quote = service.get_quote(symbol)
        price = seen[provider.id, symbol] = quote.last or quote.mid
        return (
            f"{symbol}: {price:,.6g} {quote.currency or ''} at {quote.timestamp:%Y-%m-%d %H:%M} UTC ({quote.state}); "
            f"{len(bars.candles)} daily bars up to {bars.candles[-1].timestamp:%Y-%m-%d}, "
            f"quality {bars.quality.get('score', 'not scored')} of 100"
        )

    return [_timed("prices", provider.title, partial(ask, symbol)) for symbol in SYMBOLS[provider.id]]


async def _listen(service: MarketDataService, symbol: str, seconds: float) -> int:
    """How many prices arrive over the live connection. Asking again and again does not count."""
    stream, prices = PriceStream(service, poll_seconds=3600.0), 0
    try:
        async with asyncio.timeout(seconds):
            async for event in stream.subscribe(symbol):
                prices += event["type"] == "quote"
    except TimeoutError:
        pass
    finally:
        await stream.close()
    return prices


def _news(settings: Settings, db: DatabaseManager) -> list[Row]:
    if not settings.news_sources:
        return [Row("news", "all publishers", NOT_SET_UP, "Switched off in the settings (APEX_NEWS_SOURCES).")]
    desk = NewsDesk(db, lambda: datetime.now(UTC))

    def ask(key: str) -> str:
        result = desk.refresh(key)
        if result["error"]:
            raise ApexError(result["error"])
        return f"{result['added']} headlines"

    return [_timed("news", source.title, partial(ask, source.key)) for source in SOURCES]


def check(settings: Settings, folder: Path) -> list[Row]:
    url = f"sqlite:///{(folder / 'check.db').as_posix()}"
    upgrade_database(url)
    db = DatabaseManager(url, audit_secret="only-for-this-check-" + "x" * 20)
    seen: dict[tuple[str, str], float] = {}
    rows: list[Row] = []
    providers = [p for p in build_providers(replace(settings, simulation_enabled=False)) if p.id in SYMBOLS]
    try:
        for provider in providers:
            rows += _prices(provider, db, seen)
        (one, other), limit = SAME
        for symbol in ("BTCUSD", "ETHUSD"):
            pair = seen.get((one, symbol)), seen.get((other, symbol))
            if pair[0] and pair[1]:
                gap = abs(pair[0] / pair[1] - 1.0)
                state = ANSWERED if gap <= limit else FAILED
                rows.append(Row("agreement", f"{symbol} on Kraken and Coinbase", state, f"{gap:.3%} apart"))
        binance = next((p for p in providers if p.id == "binance"), None)
        if binance is not None:
            count = asyncio.run(_listen(MarketDataService([binance], db=db), "BTCUSDT", STREAM_SECONDS))
            told = f"BTCUSDT: {count} prices in {STREAM_SECONDS:.0f} seconds"
            rows.append(Row("live stream", binance.title, ANSWERED if count else FAILED, told))
        rows += _news(settings, db)
    finally:
        for provider in providers:
            provider.close()
        db.dispose()
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ask every outside source once, for real. Reads only.")
    parser.add_argument("--json", type=Path, help="also write the result to a file")
    options = parser.parse_args(argv)
    settings = Settings.from_env(environment())
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        rows = check(settings, Path(folder))
    for row in rows:
        took = f"{row.milliseconds} ms" if row.milliseconds is not None else ""
        print(f"{row.state:10} {row.kind:11} {row.source}: {row.found} {took}".rstrip())
    failed = sum(r.state == FAILED for r in rows)
    print(f"\n{sum(r.state == ANSWERED for r in rows)} answered, {failed} failed, "
          f"{sum(r.state == NOT_SET_UP for r in rows)} not set up.")  # fmt: skip
    if options.json:
        report: dict[str, Any] = {
            "level": "L3 live, reading only", "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "version": APP_VERSION, "python": platform.python_version(), "platform": sys.platform,
            "rows": [asdict(r) for r in rows],
        }  # fmt: skip
        options.json.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
