"""What is known about each broker, and which ones this application can use.

Everything here was read in the broker's own documentation on the date shown. ``docs/BROKERS.md`` prints it as a matrix,
and the Brokers page shows it. An entry without an adapter is information only: nothing in the application can reach
that broker.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx

from adapters.brokers import alpaca, oanda, upstox, zerodha
from core.contracts.broker import Capability, Environment
from core.exceptions import InvalidRequestError
from services.brokers.adapter import BrokerAdapter
from services.brokers.permits import PermitOffice
from services.brokers.transport import BrokerTransport

CHECKED_ON = "2026-12-29"


class SignIn(Protocol):
    """Signing in on the broker's own page, where the broker works that way."""

    @staticmethod
    def address(credentials: Mapping[str, str], redirect_uri: str, state: str) -> str: ...

    @staticmethod
    def finish(
        http: BrokerTransport, credentials: Mapping[str, str], redirect_uri: str, answer: Mapping[str, str],
        now: datetime,
    ) -> dict[str, str]: ...  # fmt: skip


@dataclass(frozen=True)
class CredentialField:
    name: str
    label: str
    help: str = ""
    secret: bool = True


@dataclass(frozen=True)
class AdapterEntry:
    """How to reach one of a broker's systems."""

    make: Callable[..., BrokerAdapter]
    fields: tuple[CredentialField, ...]
    #: What the adapter can do on this system.
    capabilities: frozenset[Capability]
    sign_in: type[SignIn] | None = None
    transport: Callable[..., BrokerTransport] | None = None
    #: What to do at the broker before connecting.
    steps: tuple[str, ...] = ()


@dataclass(frozen=True)
class BrokerInfo:
    id: str
    title: str
    region: str
    account_types: str
    markets: str
    documentation: str
    sign_in: str
    session_life: str
    order_types: str
    practice: str
    streaming: str
    limits: str
    data: str
    permission: str
    terms: str
    #: "adapter", or "documentation read" when there is none.
    status: str
    #: What has been proved, in the words of the verification levels (L0 to L4).
    evidence: str
    limitations: tuple[str, ...]
    systems: Mapping[Environment, AdapterEntry] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        texts = {
            name: getattr(self, name)
            for name in (
                "id", "title", "region", "account_types", "markets", "documentation", "sign_in", "session_life",
                "order_types", "practice", "streaming", "limits", "data", "permission", "terms", "status", "evidence",
            )
        }  # fmt: skip
        return {
            **texts,
            "limitations": list(self.limitations),
            "checked_on": CHECKED_ON,
            "systems": {
                environment.value: {
                    "fields": [
                        {"name": f.name, "label": f.label, "help": f.help, "secret": f.secret} for f in entry.fields
                    ],
                    "capabilities": sorted(c.value for c in entry.capabilities),
                    "signs_in_on_broker_page": entry.sign_in is not None,
                    "steps": list(entry.steps),
                }
                for environment, entry in self.systems.items()
            },
        }


_FIXTURES = (
    "L1: tested against message shapes copied from the official documentation. Never connected to a real account or "
    "sandbox, because that needs one."
)
_READ_ONLY_RESEARCH = "None: the documentation was read. There is no code for it."
_STATIC_IP = (
    "Since 1 April 2026, orders through an interface are accepted only from a static internet address that is "
    "registered with the broker, and more than ten orders a second need a registered strategy."
)

_BROKERS = (
    BrokerInfo(
        id="upstox",
        title="Upstox",
        region="India",
        account_types="Individual trading and demat accounts",
        markets="Shares, futures, and options on NSE and BSE; commodities on MCX. The adapter handles shares.",
        documentation="https://upstox.com/developer/api-documentation/",
        sign_in="On Upstox's own page (OAuth 2.0 with an API key and secret).",
        session_life="Ends at 3:30 the next morning, Indian time. A sandbox token lasts 30 days.",
        order_types="Market, limit, stop-limit, stop-market. The adapter sends limit and stop-limit only.",
        practice="A sandbox that takes, changes, and cancels orders. It has no balances, positions, or order status.",
        streaming="WebSocket for prices and for order updates. Not used: orders are looked up instead.",
        limits="Orders: 10 a second, 500 a minute. Reading: 50 a second, 500 a minute, 2,000 in half an hour.",
        data="Live NSE and BSE prices for the account holder's private use.",
        permission="Registered with SEBI. The route for Indian shares is open to residents.",
        terms="Prices may not be shown to others or stored for them.",
        status="adapter",
        evidence=_FIXTURES,
        limitations=(
            _STATIC_IP,
            "A stop-loss cannot be attached to an order. It is a separate order, valid for the day.",
            "The sandbox cannot confirm what happened to an order, so you confirm it yourself.",
        ),
        systems={
            Environment.PRACTICE: AdapterEntry(
                make=upstox.UpstoxAdapter,
                capabilities=upstox.SANDBOX_CAPABILITIES,
                fields=(CredentialField("access_token", "Sandbox access token"),),
                steps=(
                    "Sign in at account.upstox.com/developer/apps and open the Sandbox tab.",
                    "Create a sandbox app and press Generate. The token works for 30 days.",
                ),
            ),
            Environment.LIVE: AdapterEntry(
                make=upstox.UpstoxAdapter,
                capabilities=upstox.CAPABILITIES,
                fields=(
                    CredentialField("api_key", "API key", secret=False),
                    CredentialField("api_secret", "API secret"),
                ),
                sign_in=upstox.UpstoxSignIn,
                transport=upstox.transport,
                steps=(
                    "Create an app at account.upstox.com/developer/apps.",
                    "Enter the redirect address shown below in the app, exactly as written.",
                    "Register this computer's static internet address in the app if you want to place orders.",
                ),
            ),
        },
    ),
    BrokerInfo(
        id="zerodha",
        title="Zerodha",
        region="India",
        account_types="Individual trading and demat accounts",
        markets="Shares, futures, options, and currency derivatives on NSE and BSE; MCX. The adapter handles shares.",
        documentation="https://kite.trade/docs/connect/v3/",
        sign_in="On Zerodha's own page, with an API key and secret.",
        session_life="Ends at 6:00 the next morning, Indian time.",
        order_types="Market, limit, stop-limit, stop-market. The adapter sends limit and stop-limit only.",
        practice="None. Kite Connect works with real accounts only.",
        streaming="WebSocket for prices and order updates with the paid plan. Not used.",
        limits="Orders: 10 a second, 400 a minute, 5,000 a day, 25 changes per order. Quotes: 1 a second.",
        data="None with the free personal plan. The paid plan (500 rupees a month) includes prices.",
        permission="Registered with SEBI. The route for Indian shares is open to residents.",
        terms="The personal plan is for the account holder only.",
        status="adapter",
        evidence=_FIXTURES,
        limitations=(
            _STATIC_IP,
            "There is no sandbox, so the first real test would be on a real account.",
            "Prices for the checks come from the application's own sources, because the free plan has none.",
            "A stop-loss cannot be attached to an order. It is a separate order, valid for the day.",
        ),
        systems={
            Environment.LIVE: AdapterEntry(
                make=zerodha.ZerodhaAdapter,
                capabilities=zerodha.CAPABILITIES,
                fields=(
                    CredentialField("api_key", "API key", secret=False),
                    CredentialField("api_secret", "API secret"),
                ),
                sign_in=zerodha.ZerodhaSignIn,
                transport=zerodha.transport,
                steps=(
                    "Create a personal app at developers.kite.trade.",
                    "Enter the redirect address shown below in the app, exactly as written.",
                    "Register this computer's static internet address in the app if you want to place orders.",
                ),
            )
        },
    ),
    BrokerInfo(
        id="alpaca",
        title="Alpaca",
        region="United States",
        account_types="Individual and business accounts; practice accounts for anyone with an email address",
        markets="Listed United States shares and funds, options, and crypto. The adapter handles shares and funds.",
        documentation="https://docs.alpaca.markets/",
        sign_in="API key and secret. Practice and real accounts have separate keys and addresses.",
        session_life="Until the key is deleted at Alpaca.",
        order_types="Market, limit, stop, stop-limit, trailing, and bracket. The adapter sends limit, stop-limit, "
        "and brackets.",
        practice="A full practice account with simulated fills, open to anyone.",
        streaming="WebSocket for prices and order updates. Not used: orders are looked up instead.",
        limits="About 200 requests a minute for each account. The adapter uses half.",
        data="Prices of one exchange (IEX) are free. Prices of all exchanges need a subscription.",
        permission="For residents of India, real orders are blocked here until a qualified person has confirmed the "
        "route under the Liberalised Remittance Scheme.",
        terms="Practice results are simulated and leave out some costs, as Alpaca's own documentation says.",
        status="adapter",
        evidence=_FIXTURES,
        limitations=(
            "IEX is one exchange, so its price can differ slightly from the whole market's.",
            "Real accounts can be connected for reading. Real orders are blocked for residents of India.",
        ),
        systems={
            Environment.PRACTICE: AdapterEntry(
                make=alpaca.AlpacaAdapter,
                capabilities=alpaca.CAPABILITIES,
                fields=(
                    CredentialField("key_id", "API key ID", secret=False),
                    CredentialField("secret_key", "Secret key"),
                ),
                steps=(
                    "Sign up at alpaca.markets with an email address and open the paper trading dashboard.",
                    "Generate API keys there. Paper keys start with PK.",
                ),
            ),
            Environment.LIVE: AdapterEntry(
                make=alpaca.AlpacaAdapter,
                capabilities=alpaca.CAPABILITIES,
                fields=(
                    CredentialField("key_id", "API key ID", secret=False),
                    CredentialField("secret_key", "Secret key"),
                ),
                steps=("Generate API keys in the live dashboard at alpaca.markets.",),
            ),
        },
    ),
    BrokerInfo(
        id="oanda",
        title="OANDA",
        region="Global, not India",
        account_types="Margin accounts for currency pairs; free practice accounts",
        markets="Currency pairs, and contracts for difference in some countries. The adapter handles currency pairs.",
        documentation="https://developer.oanda.com/rest-live-v20/introduction/",
        sign_in="A personal access token and the account number.",
        session_life="Until the token is revoked at OANDA.",
        order_types="Market, limit, stop with a price bound, trailing stop, attached stop-loss and take-profit.",
        practice="A full practice account on a separate address.",
        streaming="A stream of prices and of account events. Not used.",
        limits="120 requests a second, 2 new connections a second.",
        data="Live prices of the practice system for the account holder.",
        permission="Residents of India may not trade currencies with a foreign broker for real money (RBI, FEMA), so "
        "there is no adapter for the real system.",
        terms="The practice system is for testing and learning.",
        status="adapter",
        evidence=_FIXTURES,
        limitations=("Practice only. The address of the real system is not in the program.",),
        systems={
            Environment.PRACTICE: AdapterEntry(
                make=oanda.OandaAdapter,
                capabilities=oanda.CAPABILITIES,
                fields=(
                    CredentialField("access_token", "Practice access token"),
                    CredentialField("account_number", "Practice account number", "Such as 101-001-1234567-001"),
                ),
                steps=(
                    "Open a practice account at oanda.com.",
                    "In its account settings, open Manage API Access and generate a token.",
                ),
            )
        },
    ),
    BrokerInfo(
        id="interactive_brokers",
        title="Interactive Brokers",
        region="Global, with an Indian company",
        account_types="Individual, joint, and business accounts; paper accounts for clients",
        markets="Shares, options, futures, currencies, bonds, and funds in many countries",
        documentation="https://www.interactivebrokers.com/docs/web-api",
        sign_in="OAuth 2.0 with a private key, or a gateway program that the client signs in to every day.",
        session_life="A session that must be kept alive. The gateway needs a daily sign-in.",
        order_types="Nearly every type, with attached orders",
        practice="A paper account for each client",
        streaming="WebSocket for prices, orders, and trades",
        limits="50 requests a second for each user, 10 through the gateway. Going over blocks the address for "
        "10 minutes.",
        data="Real-time prices need paid subscriptions per exchange.",
        permission="Not assessed for residents of India beyond Indian exchanges.",
        terms="Free for clients.",
        status="documentation read",
        evidence=_READ_ONLY_RESEARCH,
        limitations=("Needs a funded account before the interface can be used.",),
    ),
    BrokerInfo(
        id="groww",
        title="Groww",
        region="India",
        account_types="Individual trading and demat accounts",
        markets="Shares and derivatives on NSE and BSE. No commodities.",
        documentation="https://groww.in/trade-api/docs/curl",
        sign_in="A key that is approved every day, or a key with a code generator.",
        session_life="Ends at 6:00 the next morning, Indian time.",
        order_types="Market orders, and orders with a price and a trigger price",
        practice="None mentioned",
        streaming="Not mentioned on the page that was read; prices come from ordinary requests.",
        limits="Orders: 10 a second and 250 a minute. Live prices: 10 a second and 300 a minute.",
        data="Quotes and historical prices with the subscription.",
        permission="Registered with SEBI.",
        terms="Needs an active Trading API subscription.",
        status="documentation read",
        evidence=_READ_ONLY_RESEARCH,
        limitations=(_STATIC_IP,),
    ),
    BrokerInfo(
        id="angel_one",
        title="Angel One",
        region="India",
        account_types="Individual trading and demat accounts",
        markets="Shares and derivatives on NSE and BSE; commodities on MCX",
        documentation="https://smartapi.angelone.in/docs",
        sign_in="The interface asks for the client code, the account's own PIN, and a code from a generator.",
        session_life="Not stated on the pages that were read.",
        order_types="Limit and stop-limit. Market orders are no longer accepted from programs.",
        practice="None mentioned",
        streaming="WebSocket for prices",
        limits="Fewer than 10 orders a second without a registered strategy",
        data="Prices are included and free.",
        permission="Registered with SEBI.",
        terms="Free for clients.",
        status="documentation read",
        evidence=_READ_ONLY_RESEARCH,
        limitations=(
            "Not built on purpose: this application never asks for or stores a broker's password or PIN.",
            _STATIC_IP,
        ),
    ),
    BrokerInfo(
        id="saxo",
        title="Saxo",
        region="Europe, Asia, Middle East",
        account_types="Individual and business accounts; simulation accounts for developers",
        markets="Shares, funds, bonds, options, futures, and currencies",
        documentation="https://www.developer.saxo/",
        sign_in="OAuth 2.0",
        session_life="Short tokens that are renewed. A simulation token lasts one day.",
        order_types="Market, limit, stop, stop-limit, trailing, with related orders",
        practice="A simulation system for developers",
        streaming="WebSocket for prices, orders, and positions",
        limits="120 requests a minute for each session and group, 1 order a second",
        data="Delayed prices unless the account has a subscription.",
        permission="Not assessed for residents of India.",
        terms="A real application needs Saxo's approval.",
        status="documentation read",
        evidence=_READ_ONLY_RESEARCH,
        limitations=(),
    ),
    BrokerInfo(
        id="ig",
        title="IG",
        region="Europe, Asia-Pacific, others",
        account_types="Individual accounts; demo accounts",
        markets="Contracts for difference and spread bets on indices, currencies, shares, and commodities",
        documentation="https://labs.ig.com/",
        sign_in="An API key with the account's own user name and password.",
        session_life="12 hours",
        order_types="Market, limit, stop, with guaranteed stops",
        practice="A demo system on a separate address",
        streaming="Lightstreamer for prices and trades",
        limits="60 requests a minute for each app, 30 for each account, 100 trading requests a minute",
        data="10,000 historical prices a week.",
        permission="Leveraged products with a foreign broker are not open to residents of India for real money.",
        terms="A personal key is for the account holder.",
        status="documentation read",
        evidence=_READ_ONLY_RESEARCH,
        limitations=("Not built on purpose: this application never asks for or stores a broker's password.",),
    ),
    BrokerInfo(
        id="tradestation",
        title="TradeStation",
        region="United States",
        account_types="Individual and business accounts; simulated accounts for clients",
        markets="Shares, options, and futures in the United States",
        documentation="https://api.tradestation.com/docs/",
        sign_in="OAuth 2.0, with a key that TradeStation issues on request",
        session_life="20 minutes, renewed with a longer token",
        order_types="Market, limit, stop, stop-limit, with linked orders",
        practice="A simulated system on a separate address",
        streaming="HTTP streams for prices, orders, and positions",
        limits="Accounts, orders, and positions: 320 in 5 minutes. Quotes: 500 in 5 minutes.",
        data="Real-time prices depend on the account's subscriptions.",
        permission="Not assessed for residents of India.",
        terms="A key needs a client account and a request.",
        status="documentation read",
        evidence=_READ_ONLY_RESEARCH,
        limitations=(),
    ),
)

BROKERS: Mapping[str, BrokerInfo] = {info.id: info for info in _BROKERS}


def broker_info(broker: str) -> BrokerInfo:
    info = BROKERS.get(broker.strip().lower())
    if info is None:
        raise InvalidRequestError(f"Unknown broker. Choose from {', '.join(BROKERS)}.")
    return info


def adapter_entry(broker: str, environment: Environment) -> AdapterEntry:
    info = broker_info(broker)
    entry = info.systems.get(environment)
    if entry is None:
        kinds = " or ".join(e.value for e in info.systems) or "no"
        what = f"{info.title} has {kinds} accounts here." if info.systems else f"{info.title} has no adapter."
        raise InvalidRequestError(f"This kind of account cannot be connected. {what}")
    return entry


def make_adapter(
    broker: str,
    environment: Environment,
    account_id: str,
    credentials: Mapping[str, str],
    office: PermitOffice,
    client: httpx.Client | None = None,
) -> BrokerAdapter:
    return adapter_entry(broker, environment).make(account_id, environment, credentials, office, client)
