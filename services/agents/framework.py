"""What an agent is: a named calculation with declared inputs, outputs, limits, and permissions.

An agent gets data only through its :class:`AgentContext`, which refuses anything the agent did not declare. There is
no permission for placing, changing, or cancelling an order, so no agent can do that whatever its code says. The
furthest an agent can go is to ask the risk layer whether an order *would* be allowed.
"""

from __future__ import annotations

import dataclasses
import math
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum, StrEnum
from functools import cached_property
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict

from core.contracts.market import CandleSeries, OrderBookSnapshot, TradePrint
from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import EvidenceLabel, Timeframe
from core.exceptions import ApexError, InsufficientDataError, InvalidRequestError, PermissionDeniedError
from core.observability import carry
from services.agents.manifest import declaration, fingerprint, version_of
from services.agents.tools import counted, has_range, number
from services.markets.instruments import Instrument, MarketCategory, SupportState, all_instruments, get_instrument

if TYPE_CHECKING:
    from services.risk.analytics import Holding
    from services.risk.policy import RiskPolicy


class Need(StrEnum):
    BARS = "bars"
    GROUP = "group"
    QUOTE = "quote"
    ORDER_BOOK = "order_book"
    TRADES = "trades"
    ACCOUNT = "account"
    ORDER_PREVIEW = "order_preview"
    EXPERIMENTS = "experiments"
    FORECASTS = "forecasts"
    SYSTEM = "system"
    NEWS = "news"


class Permission(StrEnum):
    """Everything an agent may be allowed to do. Placing an order is not on the list."""

    READ_MARKET = "read_market"
    READ_ACCOUNT = "read_account"
    READ_RESEARCH = "read_research"
    READ_SYSTEM = "read_system"
    PREVIEW_ORDER = "preview_order"


PERMISSION_FOR = {
    Need.BARS: Permission.READ_MARKET,
    Need.GROUP: Permission.READ_MARKET,
    Need.QUOTE: Permission.READ_MARKET,
    Need.ORDER_BOOK: Permission.READ_MARKET,
    Need.TRADES: Permission.READ_MARKET,
    Need.ACCOUNT: Permission.READ_ACCOUNT,
    Need.ORDER_PREVIEW: Permission.PREVIEW_ORDER,
    Need.EXPERIMENTS: Permission.READ_RESEARCH,
    Need.FORECASTS: Permission.READ_RESEARCH,
    Need.SYSTEM: Permission.READ_SYSTEM,
    Need.NEWS: Permission.READ_RESEARCH,
}


class AgentStatus(StrEnum):
    OK = "ok"
    #: The market data the agent needs does not exist or could not be fetched.
    NO_DATA = "no_data"
    #: The agent needs figures from the person, such as a bond yield or an entry price.
    NEEDS_INPUT = "needs_input"
    NOT_APPLICABLE = "not_applicable"
    DENIED = "denied"
    TIMEOUT = "timeout"
    FAILED = "failed"
    #: It failed several times in a row and rests for a few minutes.
    PAUSED = "paused"
    #: The person stopped the work before this agent was done.
    STOPPED = "stopped"


class NotApplicable(ApexError):  # noqa: N818 - it is a normal answer, not an error
    """The agent has nothing to say about this market or timeframe."""


class NeedsInput(ApexError):  # noqa: N818 - it is a normal answer, not an error
    """The agent cannot work without figures that only the person can give."""


class AgentCancelled(Exception):  # noqa: N818 - raised inside an agent that ran out of time
    """The runner stopped waiting for this agent."""


class AgentParams(BaseModel):
    """Settings of an agent. Unknown names are refused, so that a typing error is noticed."""

    model_config = ConfigDict(extra="forbid")


@dataclass
class AgentOutput:
    summary: str
    data: dict[str, Any]
    #: From -1 (evidence for lower prices) to 1 (evidence for higher prices). ``None`` when the agent has no view.
    stance: float | None = None
    #: From 0 to 1: how much weight the stance deserves.
    confidence: float | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AgentSpec:
    id: str
    number: int
    division: str
    title: str
    purpose: str
    method: str
    needs: tuple[Need, ...]
    params: type[AgentParams]
    outputs: Mapping[str, str]
    limitations: tuple[str, ...]
    minimum_bars: int
    timeout_seconds: float
    heavy: bool
    evidence: EvidenceLabel
    run: Callable[[AgentContext, Any], AgentOutput]

    @property
    def permissions(self) -> tuple[Permission, ...]:
        return tuple(dict.fromkeys(PERMISSION_FOR[need] for need in self.needs))

    @cached_property
    def exact_version(self) -> str:
        """The version and the code behind it, kept with every result."""
        return f"{version_of(self.id)}+{fingerprint(self.run)}"

    def as_dict(self) -> dict[str, Any]:
        module = self.run.__module__
        return {
            "id": self.id,
            "number": self.number,
            "division": self.division,
            "division_title": DIVISIONS[self.division],
            "title": self.title,
            "purpose": self.purpose,
            "method": self.method,
            "data_needed": [n.value for n in self.needs],
            "permissions": [p.value for p in self.permissions],
            "minimum_bars": self.minimum_bars,
            "timeout_seconds": self.timeout_seconds,
            "heavy": self.heavy,
            "evidence": self.evidence.value,
            "inputs": self.params.model_json_schema().get("properties", {}),
            "outputs": dict(self.outputs),
            "limitations": list(self.limitations),
            "implementation": f"{module}:{self.run.__name__}",
            **declaration(self.id, self.division, self.run, self.timeout_seconds, self.heavy),
        }


DIVISIONS = {
    "A": "Market intelligence",
    "B": "Technical analysis",
    "C": "Quantitative research",
    "D": "Market microstructure",
    "E": "Machine learning",
    "F": "Strategy research",
    "G": "Portfolio and risk",
    "H": "Execution",
    "I": "Autonomous operations",
    "J": "Independent review",
}

#: Every agent by id, in the order of the catalogue. Filled when the division modules are imported.
AGENTS: dict[str, AgentSpec] = {}

AgentFunction = Callable[["AgentContext", Any], AgentOutput]


class Division:
    def __init__(self, letter: str) -> None:
        self.letter = letter

    def agent(
        self,
        id: str,
        title: str,
        *,
        purpose: str,
        method: str,
        outputs: Mapping[str, str],
        limits: Sequence[str],
        needs: Sequence[Need] = (Need.BARS,),
        params: type[AgentParams] = AgentParams,
        minimum_bars: int = 0,
        evidence: EvidenceLabel = EvidenceLabel.CALCULATED,
        timeout: float = 20.0,
        heavy: bool = False,
    ) -> Callable[[AgentFunction], AgentFunction]:
        def register(run: AgentFunction) -> AgentFunction:
            if id in AGENTS:
                raise ValueError(f"Two agents are called {id}.")
            AGENTS[id] = AgentSpec(
                id=id, number=len(AGENTS) + 1, division=self.letter, title=title, purpose=purpose, method=method,
                needs=tuple(needs), params=params, outputs=dict(outputs), limitations=tuple(limits),
                minimum_bars=minimum_bars, timeout_seconds=timeout, heavy=heavy, evidence=evidence, run=run,
            )  # fmt: skip
            return run

        return register


@dataclass(frozen=True)
class AgentRequest:
    """What the person wants looked at. ``params`` holds settings for single agents by their id."""

    user_id: str
    instrument: str | None = None
    timeframe: Timeframe = Timeframe.D1
    bars: int = 500
    simulated: bool = False
    params: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


class AccountData(Protocol):
    """The paper account of the person who asks."""

    def portfolio(self) -> dict[str, Any]: ...
    def holdings(self) -> list[Holding]: ...
    def limits(self) -> RiskPolicy: ...
    def orders(self) -> list[dict[str, Any]]: ...
    def fills(self) -> list[dict[str, Any]]: ...
    def analytics(self) -> dict[str, Any]: ...
    def ledger(self) -> list[dict[str, Any]]: ...
    def discrepancies(self) -> dict[str, Any]: ...
    def rate(self, currency: str) -> float: ...


class AgentData(Protocol):
    """The only door between agents and the rest of the application."""

    account: AccountData

    def bars(self, symbol: str, timeframe: Timeframe, count: int) -> CandleSeries: ...
    def quote(self, symbol: str) -> MarketQuote: ...
    def order_books(self, symbol: str, samples: int) -> list[OrderBookSnapshot]: ...
    def trades(self, symbol: str) -> list[TradePrint]: ...
    def preview_order(self, order: Mapping[str, Any]) -> dict[str, Any]: ...
    def experiments(self) -> list[dict[str, Any]]: ...
    def experiment(self, run_id: str) -> dict[str, Any]: ...
    def repeat_experiment(self, run_id: str) -> dict[str, Any]: ...
    def forecasts(self) -> list[dict[str, Any]]: ...
    def system(self, part: str) -> Any: ...
    def news(self, symbol: str) -> dict[str, Any]: ...


#: What stands for "the market" when an instrument is compared with it.
BENCHMARKS = {
    MarketCategory.INDIAN_EQUITIES: "NIFTY50",
    MarketCategory.INDICES: "NIFTY50",
    MarketCategory.GLOBAL_EQUITIES: "SPY",
    MarketCategory.INTERNATIONAL_EQUITIES: "SPY",
    MarketCategory.CRYPTOCURRENCIES: "BTCUSD",
    MarketCategory.COMMODITIES: "GLD",
    MarketCategory.ENERGY: "USO",
    MarketCategory.FIXED_INCOME: "TLT",
    MarketCategory.FOREIGN_EXCHANGE: "EURUSD",
}
_NOT_PEERS = frozenset({"RELIANCE.BO", "HDFCBANK.BO", "TCS.BO", "USDTUSD", "SPY", "QQQ", "TLT", "GLD", "USO", "KRBN"})


def same_asset(a: Instrument, b: Instrument) -> bool:
    """Whether two instruments are one coin priced in two currencies, such as Bitcoin in dollars and in Tether."""
    crypto = MarketCategory.CRYPTOCURRENCIES
    return a.category is crypto and b.category is crypto and a.base_currency == b.base_currency


def peers_of(instrument: Instrument, limit: int = 30) -> list[str]:
    """Other instruments of the same market that have prices, the same currency first."""
    same = [
        i
        for i in all_instruments()
        if i.category is instrument.category
        and i.symbol != instrument.symbol
        and i.symbol not in _NOT_PEERS
        and i.support in (SupportState.PAPER, SupportState.DATA_ONLY)
        and not (i.isin and i.isin == instrument.isin)
    ]
    if instrument.category is MarketCategory.CRYPTOCURRENCIES:
        same = [i for i in same if i.quote_currency == instrument.quote_currency]
    return [i.symbol for i in same][:limit]


class AgentContext:
    """What one run of one agent may see."""

    def __init__(
        self, spec: AgentSpec, request: AgentRequest, data: AgentData, now: datetime, cancelled: threading.Event
    ) -> None:
        self._spec = spec
        self._request = request
        self._data = data
        self._cancelled = cancelled
        self.now = now
        self.warnings: list[str] = []
        self.sources: list[dict[str, Any]] = []
        #: Instruments of a group that had no usable data, with the reason.
        self.missing: dict[str, str] = {}

    # Guards ---------------------------------------------------------------------------------------------------

    def _declared(self, *needs: Need) -> None:
        self.check()
        if not set(needs) & set(self._spec.needs):
            raise PermissionDeniedError(f"The agent '{self._spec.id}' did not declare that it needs {needs[0].value}.")

    def check(self) -> None:
        """Long calculations call this between steps, so that a stopped agent really stops."""
        if self._cancelled.is_set():
            raise AgentCancelled

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    # The instrument -------------------------------------------------------------------------------------------

    @property
    def user_id(self) -> str:
        return self._request.user_id

    @property
    def has_instrument(self) -> bool:
        return self._request.instrument is not None

    @property
    def instrument(self) -> Instrument:
        if self._request.instrument is None:
            raise NeedsInput("Choose an instrument first.")
        return get_instrument(self._request.instrument)

    @property
    def timeframe(self) -> Timeframe:
        return self._request.timeframe

    @property
    def benchmark(self) -> str:
        """The market index for this instrument, or a refusal when it is the index itself."""
        symbol = BENCHMARKS.get(self.instrument.category)
        if symbol is None or symbol == self.instrument.symbol or same_asset(self.instrument, get_instrument(symbol)):
            raise NotApplicable("There is no separate market index to compare this instrument with.")
        return symbol

    def peers(self, limit: int = 30) -> list[str]:
        return peers_of(self.instrument, limit)

    def price(self, value: float | None) -> str:
        """A price with as many decimals as the instrument has. Two decimals would turn 0.04739 into 0.05."""
        return number(value, self.instrument.precision)

    # Market data ----------------------------------------------------------------------------------------------

    def _seen(self, series: CandleSeries) -> CandleSeries:
        entry = {
            "symbol": series.symbol, "timeframe": series.timeframe.value, "source": series.source,
            "data_class": series.data_class.value, "state": series.state.value, "bars": len(series),
            "last_bar": clean(series.end), "is_real": series.is_real,
        }  # fmt: skip
        if entry not in self.sources:
            self.sources.append(entry)
        return series

    def bars(
        self,
        count: int | None = None,
        timeframe: Timeframe | str | None = None,
        *,
        symbol: str | None = None,
        minimum: int | None = None,
    ) -> CandleSeries:
        """Completed bars, by default of the asked instrument and timeframe."""
        self._declared(Need.BARS, *((Need.GROUP,) if symbol else ()))
        frame = Timeframe.parse(timeframe) if timeframe is not None else self.timeframe
        wanted = max(count or self._request.bars, self._spec.minimum_bars)
        series = self._data.bars(symbol or self.instrument.symbol, frame, wanted)
        needed = self._spec.minimum_bars if minimum is None else minimum
        if len(series) < max(2, needed):
            raise InsufficientDataError(
                f"This needs at least {max(2, needed)} {frame.value} bars of {series.symbol}, and only {len(series)} "
                "are available."
            )
        return self._seen(series)

    def daily(self, count: int = 500, *, symbol: str | None = None, minimum: int | None = None) -> CandleSeries:
        return self.bars(count, Timeframe.D1, symbol=symbol, minimum=minimum)

    def ranged(self, series: CandleSeries) -> CandleSeries:
        """The same bars, or a refusal when they are single prices and the agent reads their highs, lows, or opens."""
        if not has_range(series):
            raise NotApplicable(
                "This source gives one price for each day, so the bars have no open, high, or low to read."
            )
        return series

    def group(
        self,
        symbols: Iterable[str],
        *,
        count: int = 260,
        timeframe: Timeframe = Timeframe.D1,
        minimum_bars: int = 60,
        minimum: int = 2,
    ) -> dict[str, CandleSeries]:
        """Bars of several instruments. The ones without data are left out and listed in ``missing``."""
        self._declared(Need.GROUP)

        def load(symbol: str) -> CandleSeries | ApexError:
            try:
                return self._data.bars(symbol, timeframe, count)
            except ApexError as exc:
                return exc

        found: dict[str, CandleSeries] = {}
        wanted = list(dict.fromkeys(symbols))
        # The first time, each history is downloaded, and 23 shares one after the other take longer than an agent may.
        # Only the Indian source allows many calls a second; the others would refuse some of them.
        indian = all(get_instrument(s).category is MarketCategory.INDIAN_EQUITIES for s in wanted)
        pool = ThreadPoolExecutor(max_workers=6 if indian else 1, thread_name_prefix="prices")
        try:
            for symbol, series in zip(wanted, pool.map(carry(load), wanted), strict=True):
                self.check()
                if isinstance(series, ApexError):
                    self.missing[symbol] = series.message
                elif len(series) < minimum_bars:
                    self.missing[symbol] = f"Only {len(series)} bars."
                else:
                    found[symbol] = self._seen(series)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if len(found) < minimum:
            reasons = " ".join(f"{k}: {v.rstrip('.')}." for k, v in list(self.missing.items())[:2])
            raise InsufficientDataError(
                f"This needs prices of at least {counted(minimum, 'instrument')}, and has {len(found) or 'none'}. "
                f"{reasons}".strip()
            )
        return found

    def quote(self) -> MarketQuote:
        self._declared(Need.QUOTE)
        quote = self._data.quote(self.instrument.symbol)
        self.sources.append(
            {
                "symbol": quote.instrument, "source": quote.provider, "data_class": quote.data_class.value,
                "state": quote.state.value, "price_time": quote.timestamp.isoformat(),
                "is_real": quote.data_class.is_real,
            }
        )  # fmt: skip
        if quote.is_stale and quote.stale_reason:
            self.warn(quote.stale_reason)
        return quote

    def order_books(self, samples: int = 1) -> list[OrderBookSnapshot]:
        """Real order books only. No source, no book: nothing is made up from prices."""
        self._declared(Need.ORDER_BOOK)
        books = self._data.order_books(self.instrument.symbol, samples)
        self.sources.append(
            {
                "symbol": books[-1].symbol, "source": books[-1].source, "data_class": "live", "state": "live",
                "price_time": books[-1].retrieved_at.isoformat(), "is_real": True,
            }
        )  # fmt: skip
        return books

    def trades(self) -> list[TradePrint]:
        self._declared(Need.TRADES)
        prints = self._data.trades(self.instrument.symbol)
        if not prints:
            raise InsufficientDataError("The source sent no trades.")
        self.sources.append(
            {
                "symbol": self.instrument.symbol, "source": "trades", "data_class": "live", "state": "live",
                "price_time": prints[-1].timestamp.isoformat(), "is_real": True,
            }
        )  # fmt: skip
        return prints

    # The rest of the application ------------------------------------------------------------------------------

    @property
    def account(self) -> AccountData:
        self._declared(Need.ACCOUNT)
        return self._data.account

    def preview_order(self, order: Mapping[str, Any]) -> dict[str, Any]:
        """Ask the independent risk layer whether an order would be allowed. Nothing is placed."""
        self._declared(Need.ORDER_PREVIEW)
        return self._data.preview_order(order)

    def experiments(self) -> list[dict[str, Any]]:
        self._declared(Need.EXPERIMENTS)
        return self._data.experiments()

    def experiment(self, run_id: str) -> dict[str, Any]:
        self._declared(Need.EXPERIMENTS)
        return self._data.experiment(run_id)

    def repeat_experiment(self, run_id: str) -> dict[str, Any]:
        self._declared(Need.EXPERIMENTS)
        return self._data.repeat_experiment(run_id)

    def forecasts(self) -> list[dict[str, Any]]:
        self._declared(Need.FORECASTS)
        return self._data.forecasts()

    def system(self, part: str) -> Any:
        self._declared(Need.SYSTEM)
        return self._data.system(part)

    def news(self) -> dict[str, Any]:
        """News and events entered about the asked instrument."""
        self._declared(Need.NEWS)
        return self._data.news(self.instrument.symbol)


@dataclass(frozen=True)
class AgentResult:
    agent_id: str
    title: str
    division: str
    status: AgentStatus
    summary: str
    duration_ms: float
    evidence: str
    stance: float | None = None
    confidence: float | None = None
    data: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    is_real_data: bool | None = None
    run_id: str | None = None
    version: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {**dataclasses.asdict(self), "status": self.status.value, "duration_ms": round(self.duration_ms, 1)}


def clean(value: Any) -> Any:
    """Plain JSON values. A number that is not finite becomes ``None``, never a made-up one."""
    if value is None or isinstance(value, str | bool):
        return value.value if isinstance(value, Enum) else value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, int | np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        number = float(value)
        return float(f"{number:.8g}") if math.isfinite(number) else None
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, np.ndarray):
        return [clean(v) for v in value.tolist()]
    if isinstance(value, Mapping):
        return {str(clean(k)): clean(v) for k, v in value.items()}
    if hasattr(value, "as_dict"):
        return clean(value.as_dict())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return clean(dataclasses.asdict(value))
    if isinstance(value, Iterable):
        return [clean(v) for v in value]
    return str(value)


def parse_params(spec: AgentSpec, raw: Mapping[str, Any]) -> AgentParams:
    try:
        return spec.params.model_validate(dict(raw))
    except ValueError as exc:
        details: list[dict[str, Any]] = getattr(exc, "errors", list)()
        first = details[0] if details else {}
        place = ".".join(str(p) for p in first.get("loc", ()))
        raise InvalidRequestError(
            f"Setting '{place or 'unknown'}' of the agent '{spec.id}' is not valid: {first.get('msg', exc)}."
        ) from exc
