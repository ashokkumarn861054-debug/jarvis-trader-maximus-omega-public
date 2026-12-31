"""A running application with scripted prices, for tests of the HTTP interface."""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from apps.api.container import AppContainer
from apps.api.main import create_app
from core.configuration.settings import Settings
from core.contracts.vocabulary import DataClass, Timeframe
from services.market_data.service import MarketDataService
from tests.support.ai import FakeProvider
from tests.support.broker import FakeUpstox
from tests.support.market import NSE_OPEN, Clock, ScriptedProvider

PASSWORD = "correct horse battery"  # noqa: S105
SHARE = "RELIANCE.NS"


@dataclass
class Server:
    client: TestClient
    container: AppContainer
    clock: Clock
    provider: ScriptedProvider
    #: The pretend Upstox, when the test asked for one.
    broker: FakeUpstox | None = None
    _count: Iterator[int] = field(default_factory=lambda: itertools.count(1))

    def person(self, name: str = "alice", role: str | None = None) -> Person:
        """Register someone and sign them in. ``role`` is set by the operator's own route."""
        email = f"{name}@example.test"
        user = self.container.accounts.register(email, PASSWORD, role=role)
        self.container.paper.ensure_account(user.id)
        return Person(self, user.id, email, {"Authorization": f"Bearer {self.container.accounts.issue_token(user)}"})

    def order(self, quantity: float = 10.0, **extra: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "instrument": SHARE,
            "side": "BUY",
            "order_type": "MARKET",
            "quantity_lots": quantity,
            "stop_loss": 970.0,
            "idempotency_key": f"order-{next(self._count):06d}",
        }
        return {**body, **extra}


@dataclass
class Person:
    server: Server
    user_id: str
    email: str
    headers: dict[str, str]

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = {**self.headers, **kwargs.pop("headers", {})}
        return self.server.client.request(method, f"/api/v1{path}", headers=headers, **kwargs)

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, json: Any = None, **kwargs: Any) -> httpx.Response:
        return self.request("POST", path, json=json, **kwargs)

    def put(self, path: str, json: Any = None, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", path, json=json, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", path, **kwargs)

    def key(self, scopes: str, **extra: Any) -> Person:
        """The same person, using an API key with these permissions."""
        made = self.post("/keys", {"name": "test key", "scopes": scopes, **extra})
        assert made.status_code == 200, made.text
        return Person(self.server, self.user_id, self.email, {"X-API-Key": made.json()["api_key"]})


def test_settings(folder: Path, **changes: Any) -> Settings:
    base = Settings(
        env="test",
        database_url=f"sqlite:///{folder.as_posix()}/test.db",
        data_dir=folder,
        storage_dir=folder / "uploads",
        rate_limit_per_minute=100_000,
        worker_enabled=False,
        news_sources=False,
        log_level="CRITICAL",
    )
    return replace(base, **changes)


# Its name starts with "test", but it is a helper.
test_settings.__test__ = False  # type: ignore[attr-defined]


def make_server(
    folder: Path,
    *,
    now: datetime = NSE_OPEN,
    data_class: DataClass = DataClass.LIVE,
    with_broker: bool = False,
    ai: Sequence[FakeProvider] = (),
    news: httpx.Client | None = None,
    **changes: Any,
) -> Server:
    """The application and its scripted prices, before it starts."""
    settings = test_settings(folder, **({"news_sources": news is not None} | changes))
    clock = Clock(now)
    provider = ScriptedProvider(clock, data_class=data_class)
    provider.set_price(SHARE, 999.9, 1000.1)
    closes = [1000.0 * (1 + 0.005 * (1 if i % 2 else -1) + 0.0002 * i) for i in range(400)]
    provider.set_closes(SHARE, Timeframe.D1, closes, volume=2_000_000.0)
    broker = FakeUpstox(clock) if with_broker else None
    container = AppContainer(
        settings,
        market_data=lambda db: MarketDataService(
            [provider], db=db, stale_after_seconds=60, clock=clock, monotonic=clock.monotonic
        ),
        clock=clock,
        broker_client=broker.client() if broker else None,
        news_client=news,
        ai_providers={p.id: p for p in ai} if ai else None,
    )
    return Server(TestClient(create_app(container=container)), container, clock, provider, broker)


@contextmanager
def running_server(folder: Path, **options: Any) -> Iterator[Server]:
    server = make_server(folder, **options)
    with server.client:
        yield server
