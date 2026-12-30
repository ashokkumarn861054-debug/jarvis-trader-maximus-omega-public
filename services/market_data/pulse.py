"""Many instruments at a glance: the day's change, the recent path, and where the price stands in its year.

Every number comes from a quote and from completed daily bars. A number that cannot be known is ``None``; nothing is
filled in. The change is measured from the last completed daily close before the quote's own trading day.
"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, Timeframe
from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataState
from core.exceptions import ApexError
from core.observability import carry
from services.market_data.service import MarketDataService, trading_day
from services.markets.instruments import Instrument

#: A year and a little more: about 252 bars on an exchange, 365 where every day trades.
_BARS = 265
_BARS_EVERY_DAY = 380
_SPARK = 30
_SPANS = {"week": 5, "month": 21, "quarter": 63, "year": 252}


def _reading(instrument: Instrument, quote: MarketQuote, series: CandleSeries | None) -> dict[str, Any]:
    last = quote.last if quote.last is not None else quote.mid
    out: dict[str, Any] = {
        "previous_close": None, "change": None, "change_pct": None, "spark": [], "returns_pct": {},
        "year_high": None, "year_low": None, "year_position": None, "volatility_pct": None,
        "history_source": None, "history_bars": 0,
    }  # fmt: skip
    if series is None:
        return out
    day = trading_day(quote.timestamp, instrument)
    # The bar of the quote's own day may already be complete. It is the same day, so it is not the reference.
    past = [c for c in series.candles if c.timestamp.date() < day]
    if not past:
        return out
    closes = [c.close for c in past]
    previous = closes[-1]
    out["history_source"], out["history_bars"] = series.source, len(series)
    out["previous_close"], out["change"] = previous, last - previous
    out["change_pct"] = 100.0 * (last / previous - 1.0) if previous > 0 else None
    out["spark"] = [*closes[-_SPARK:], last]
    span = 7 if instrument.calendar.kind == "continuous" else 5
    spans = {name: bars * span // 5 if name != "year" else (365 if span == 7 else 252) for name, bars in _SPANS.items()}
    out["returns_pct"] = {
        name: 100.0 * (last / closes[-bars] - 1.0) if len(closes) >= bars and closes[-bars] > 0 else None
        for name, bars in spans.items()
    }
    high = max(last, *(c.high for c in past[-spans["year"] :]))
    low = min(last, *(c.low for c in past[-spans["year"] :]))
    out["year_high"], out["year_low"] = high, low
    out["year_position"] = (last - low) / (high - low) if high > low else None
    # A year needs most of a year's bars, or the word would promise more than there is.
    out["year_is_complete"] = len(past) >= int(spans["year"] * 0.95)
    if len(closes) >= 21:
        moves = np.diff(np.log(np.asarray(closes[-21:], dtype=np.float64)))
        yearly = instrument.calendar.periods_per_year(Timeframe.D1)
        out["volatility_pct"] = float(100.0 * moves.std(ddof=1) * np.sqrt(yearly))
    return out


def no_price(symbol: str, reason: ApexError) -> dict[str, Any]:
    """The row of an instrument that has no price: the reason, and never a zero or an older number."""
    return {
        "instrument": symbol.upper(),
        "state": DataState.UNAVAILABLE.value,
        "error": reason.code,
        "detail": reason.message,
    }


def _one(market: MarketDataService, symbol: str) -> dict[str, Any]:
    try:
        instrument = market.resolve(symbol)
        quote = market.get_quote(instrument.symbol)
    except ApexError as exc:
        return no_price(symbol, exc)
    # A practice price is compared with practice history, never with a real one.
    simulated = quote.data_class.value == "simulated"
    series: CandleSeries | None
    try:
        series = market.get_candles(
            instrument.symbol,
            Timeframe.D1,
            _BARS_EVERY_DAY if instrument.calendar.kind == "continuous" else _BARS,
            allow_simulated=simulated,
            simulated_only=simulated,
        )
    except ApexError:
        series = None
    return {
        **quote.model_dump(mode="json"),
        "name": instrument.name,
        "category": instrument.category.value,
        "sector": instrument.sector,
        "calendar": instrument.calendar_id,
        **_reading(instrument, quote, series),
    }


def market_pulse(market: MarketDataService, symbols: Sequence[str]) -> list[dict[str, Any]]:
    """One reading per symbol, in the given order. A symbol without a price has an ``error`` instead."""
    wanted = list(dict.fromkeys(s.strip() for s in symbols if s.strip()))
    if not wanted:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(wanted))) as pool:
        return list(pool.map(carry(lambda symbol: _one(market, symbol)), wanted))
