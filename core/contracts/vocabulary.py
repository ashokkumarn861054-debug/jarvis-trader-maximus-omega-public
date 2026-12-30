"""Enumerations shared by schemas and services: timeframes, data classes, and evidence labels."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum

from core.exceptions import InvalidRequestError

#: Names that are not the id with a capital letter. The pages have the same list in ``ui.js``. The European Central
#: Bank asks to be named wherever its rates are shown.
_SOURCE_NAMES = {
    "ecb": "the European Central Bank",
    "twelve_data": "Twelve Data",
    "alpha_vantage": "Alpha Vantage",
}


def source_name(source: str) -> str:
    """A price source by its proper name, for a sentence that people read."""
    return _SOURCE_NAMES.get(source) or source.replace("_", " ").strip().capitalize()


class DataClass(StrEnum):
    """How a price reached the platform. Shown next to every number that depends on it."""

    LIVE = "live"
    DELAYED = "delayed"
    END_OF_DAY = "end_of_day"
    HISTORICAL_FILE = "historical_file"
    SIMULATED = "simulated"

    @property
    def is_real(self) -> bool:
        return self is not DataClass.SIMULATED


class DataState(StrEnum):
    """What a reader has to know about a number before using it. One of these words stands beside every price."""

    LIVE = "live"
    DELAYED = "delayed"
    HISTORICAL = "historical"
    CACHED = "cached"
    UNCONFIRMED = "unconfirmed"
    SIMULATED = "simulated"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


#: What each state means, in the words of the interface (``STATES`` in ``apps/web/js/ui.js``).
STATE_MEANINGS: dict[DataState, str] = {
    DataState.LIVE: "The newest price, while the market is open.",
    DataState.DELAYED: "The source holds its prices back for some minutes.",
    DataState.HISTORICAL: "A finished bar, a day's close, or the last price before the market closed.",
    DataState.CACHED: "Kept from earlier, because no source has given a newer one.",
    DataState.UNCONFIRMED: "A sudden jump. No order, alert, or paper fill uses it until it is confirmed.",
    DataState.SIMULATED: "Made by this program for practice. It is not a market price.",
    DataState.ESTIMATED: "Worked out from other numbers, not observed.",
    DataState.UNAVAILABLE: "No source could give it. The reason stands beside it.",
}


class PriceKind(StrEnum):
    """What a price is a price of. A reference rate or a middle price is not something anybody traded at."""

    LAST = "last"
    BID = "bid"
    ASK = "ask"
    MID = "mid"
    CLOSE = "close"
    SETTLEMENT = "settlement"
    REFERENCE = "reference"
    INDICATIVE = "indicative"


class EvidenceLabel(StrEnum):
    """What kind of statement a result is. The interface renders each kind differently."""

    VERIFIED_FACT = "verified_fact"
    CALCULATED = "calculated"
    MODEL_OUTPUT = "model_output"
    HYPOTHESIS = "hypothesis"
    FORECAST = "forecast"
    RISK_WARNING = "risk_warning"
    ACCOUNT_STATE = "account_state"
    PROXY_ESTIMATE = "proxy_estimate"
    SIMULATED = "simulated"


class Timeframe(StrEnum):
    S1 = "S1"
    M1 = "M1"
    M3 = "M3"
    M5 = "M5"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H2 = "H2"
    H4 = "H4"
    H8 = "H8"
    H12 = "H12"
    D1 = "D1"
    W1 = "W1"
    MN1 = "MN1"

    @property
    def seconds(self) -> int:
        return _TIMEFRAME_SECONDS[self]

    @property
    def delta(self) -> timedelta:
        return timedelta(seconds=self.seconds)

    @property
    def is_intraday(self) -> bool:
        return self.seconds < 86_400

    @classmethod
    def parse(cls, raw: str | Timeframe) -> Timeframe:
        if isinstance(raw, Timeframe):
            return raw
        key = raw.strip().upper()
        key = _TIMEFRAME_ALIASES.get(key, key)
        try:
            return cls(key)
        except ValueError as exc:
            allowed = ", ".join(t.value for t in cls)
            raise InvalidRequestError(f"Unsupported timeframe '{raw}'. Use one of: {allowed}.") from exc


_TIMEFRAME_SECONDS: dict[Timeframe, int] = {
    Timeframe.S1: 1,
    Timeframe.M1: 60,
    Timeframe.M3: 180,
    Timeframe.M5: 300,
    Timeframe.M15: 900,
    Timeframe.M30: 1_800,
    Timeframe.H1: 3_600,
    Timeframe.H2: 7_200,
    Timeframe.H4: 14_400,
    Timeframe.H8: 28_800,
    Timeframe.H12: 43_200,
    Timeframe.D1: 86_400,
    Timeframe.W1: 604_800,
    Timeframe.MN1: 2_629_746,
}

_TIMEFRAME_ALIASES: dict[str, str] = {
    "1S": "S1",
    "1M": "M1",
    "1MIN": "M1",
    "3M": "M3",
    "5M": "M5",
    "5MIN": "M5",
    "15M": "M15",
    "15MIN": "M15",
    "30M": "M30",
    "30MIN": "M30",
    "1H": "H1",
    "60M": "H1",
    "2H": "H2",
    "4H": "H4",
    "8H": "H8",
    "12H": "H12",
    "1D": "D1",
    "DAILY": "D1",
    "1DAY": "D1",
    "1W": "W1",
    "WEEKLY": "W1",
    "1WEEK": "W1",
    "1MO": "MN1",
    "MONTHLY": "MN1",
    "1MONTH": "MN1",
    "MN": "MN1",
}
