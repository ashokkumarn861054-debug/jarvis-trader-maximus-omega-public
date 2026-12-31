"""Typed Pydantic v2 contracts and domain schemas.

Enforces strict separation between:
1. Visually observed facts
2. OCR-extracted text
3. Externally verified market data
4. Deterministic calculations
5. AI-generated interpretations
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from core.contracts.vocabulary import DataClass, DataState, PriceKind


class MarketClass(StrEnum):
    FOREX = "forex"
    STOCKS = "stocks"
    INDICES = "indices"
    ETFS = "etfs"
    CRYPTO = "crypto"
    COMMODITIES = "commodities"
    UNKNOWN = "unknown"


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"


class OrderStatus(StrEnum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    CLOSED = "CLOSED"


class OHLCVCandle(BaseModel):
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = Field(ge=0.0)


class MarketQuote(BaseModel):
    """A price with enough context to decide whether it can be trusted.

    ``timestamp`` is when the price was true at the source, not when it was fetched. ``spread_is_estimated``
    is set when the source supplies one price only and the bid and ask come from a typical spread.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    instrument: str
    market: MarketClass
    bid: float
    ask: float
    spread: float
    timestamp: datetime
    provider: str
    data_class: DataClass = DataClass.SIMULATED
    last: float | None = None
    currency: str | None = None
    spread_is_estimated: bool = False
    retrieved_at: datetime | None = None
    session_open: bool | None = None
    is_verified_external: bool = False
    #: What ``last`` is a price of, and the instrument's name at the source.
    price_kind: PriceKind = PriceKind.LAST
    source_symbol: str | None = None
    #: Why the price is not believed yet. It then counts as out of date (``services/market_data/quarantine.py``).
    doubt: str | None = None
    is_stale: bool = False
    staleness_seconds: float = 0.0
    stale_reason: str | None = None

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def state(self) -> DataState:
        """The one word that stands beside this price."""
        if self.data_class is DataClass.SIMULATED:
            return DataState.SIMULATED
        if self.doubt is not None:
            return DataState.UNCONFIRMED
        if self.is_stale:
            return DataState.CACHED
        if self.session_open is False or self.data_class in (DataClass.END_OF_DAY, DataClass.HISTORICAL_FILE):
            return DataState.HISTORICAL
        return DataState.DELAYED if self.data_class is DataClass.DELAYED else DataState.LIVE


class ImageQualityReport(BaseModel):
    width: int
    height: int
    aspect_ratio: float
    file_size_bytes: int
    mime_type: str
    sha256: str
    blur_score: float
    brightness_mean: float
    contrast_std: float
    is_low_resolution: bool
    is_cropped_suspected: bool
    warnings: list[str] = Field(default_factory=list)


class VisualChartElements(BaseModel):
    chart_bbox: tuple[int, int, int, int]
    price_axis_bbox: tuple[int, int, int, int] | None = None
    time_axis_bbox: tuple[int, int, int, int] | None = None
    green_candle_ratio: float
    red_candle_ratio: float
    estimated_candle_count: int
    detected_horizontal_lines: int
    detected_trendlines: int
    chart_type_guess: Literal["candlestick", "line_or_area", "unknown"]
    dark_theme_detected: bool


class OCRExtractionResult(BaseModel):
    status: Literal["read", "unavailable", "failed"] = "read"
    raw_text: str
    sanitized_text: str
    prompt_injection_detected: bool = False
    injection_patterns_matched: list[str] = Field(default_factory=list)
    detected_instrument: str | None = None
    instrument_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    detected_timeframe: str | None = None
    timeframe_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    detected_exchange_or_broker: str | None = None
    detected_indicators: list[str] = Field(default_factory=list)
    extracted_price_ticks: list[float] = Field(default_factory=list)
    extracted_annotations: list[str] = Field(default_factory=list)


class StructureEvent(BaseModel):
    event_type: str
    direction: Literal["bullish", "bearish", "neutral"]
    price: float
    candle_index: int
    description: str


#: Larger orders are refused before the risk check looks at them.
MAX_ORDER_QUANTITY = 10_000_000.0


class OrderTerms(BaseModel):
    """What every order says, whichever account it is for.

    ``quantity_lots`` is lots for currencies and units, shares, or coins elsewhere. An unknown field is refused,
    so an order never goes on without a stop-loss whose name was misspelled.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    instrument: str = Field(min_length=1, max_length=32)
    side: OrderSide
    quantity_lots: float = Field(gt=0.0, le=MAX_ORDER_QUANTITY)
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = Field(default=None, gt=0.0)
    stop_price: float | None = Field(default=None, gt=0.0)
    stop_loss: float | None = Field(default=None, gt=0.0)
    take_profit: float | None = Field(default=None, gt=0.0)
    expires_at: datetime | None = None
    signal_timestamp: datetime | None = None
    idempotency_key: str = Field(min_length=4, max_length=128)
    analysis_id: str | None = Field(default=None, max_length=64)
    strategy_tag: str | None = Field(default=None, max_length=64)


class DemoOrderRequest(OrderTerms):
    """A paper order."""

    account_mode: Literal["demo"] = "demo"


class RiskCheck(BaseModel):
    """One risk control and what it found."""

    control: str
    passed: bool
    detail: str
    value: float | None = None
    limit: float | None = None


class RiskDecision(BaseModel):
    approved: bool
    reasons: list[str] = Field(default_factory=list)
    computed_risk_amount: float = 0.0
    computed_risk_pct: float = 0.0
    evaluated_at: datetime
    checks: list[RiskCheck] = Field(default_factory=list)
    order_fingerprint: str = ""
    approval_token: str | None = None
    account_currency: str = "USD"
    order_value: float = 0.0
    fx_rate: float = 1.0
