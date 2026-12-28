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
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from core.contracts.vocabulary import DataClass


class EvidenceCategory(StrEnum):
    VISUAL_OBSERVATION = "visual_observation"
    OCR_EXTRACTED_TEXT = "ocr_extracted_text"
    VERIFIED_MARKET_DATA = "verified_market_data"
    DETERMINISTIC_CALCULATION = "deterministic_calculation"
    AI_INTERPRETATION = "ai_interpretation"


class TradeAction(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    WAIT = "WAIT"
    NO_TRADE = "NO TRADE"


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


class EvidenceItem(BaseModel):
    category: EvidenceCategory
    source: str
    statement: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    region_bbox: tuple[int, int, int, int] | None = None
    candle_index: int | None = None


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
    is_stale: bool = False
    staleness_seconds: float = 0.0
    stale_reason: str | None = None

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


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


class ScreenshotIntelligenceResult(BaseModel):
    screenshot_id: str
    quality: ImageQualityReport
    visual_elements: VisualChartElements
    ocr: OCRExtractionResult
    possible_instrument: str | None = None
    possible_market: MarketClass = MarketClass.UNKNOWN
    possible_timeframe: str | None = None
    extraction_confidences: dict[str, float] = Field(default_factory=dict)
    missing_information: list[str] = Field(default_factory=list)
    unsupported_or_ambiguous: list[str] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)


class IndicatorSnapshot(BaseModel):
    candle_count: int
    last_close: float
    ema_20: float | None = None
    ema_50: float | None = None
    ema_200: float | None = None
    sma_20: float | None = None
    sma_50: float | None = None
    rsi_14: float | None = None
    macd_line: float | None = None
    macd_signal: float | None = None
    macd_histogram: float | None = None
    atr_14: float | None = None
    bb_upper: float | None = None
    bb_middle: float | None = None
    bb_lower: float | None = None
    stoch_k: float | None = None
    stoch_d: float | None = None
    volume_sma_20: float | None = None
    volume_ratio: float | None = None
    momentum_10: float | None = None
    annualized_volatility: float | None = None
    trend_strength_score: float | None = None
    ma_crossover: Literal["bullish", "bearish", "none"] = "none"
    support_levels: list[float] = Field(default_factory=list)
    resistance_levels: list[float] = Field(default_factory=list)
    last_candle_pattern: str = "neutral"
    warnings: list[str] = Field(default_factory=list)


class StructureEvent(BaseModel):
    event_type: str
    direction: Literal["bullish", "bearish", "neutral"]
    price: float
    candle_index: int
    description: str


class Zone(BaseModel):
    zone_type: Literal["support", "resistance", "supply", "demand", "fvg_bullish", "fvg_bearish"]
    low: float
    high: float
    candle_index: int


class MarketStructureResult(BaseModel):
    regime: Literal["uptrend", "downtrend", "range", "ambiguous"]
    swing_highs: list[tuple[int, float]] = Field(default_factory=list)
    swing_lows: list[tuple[int, float]] = Field(default_factory=list)
    sequence_labels: list[str] = Field(default_factory=list)
    events: list[StructureEvent] = Field(default_factory=list)
    zones: list[Zone] = Field(default_factory=list)
    multi_timeframe_alignment: str = "not_evaluated"
    warnings: list[str] = Field(default_factory=list)


class PriceRange(BaseModel):
    low: float
    high: float


class TradeDecisionReport(BaseModel):
    """Complete 23-field professional trade decision report (Section 8)."""

    analysis_id: str
    # 1-23 required fields:
    instrument: str
    market: MarketClass
    timeframe: str
    direction: TradeAction
    entry_zone: PriceRange | None = None
    confirmation_trigger: str
    stop_loss: float | None = None
    take_profit_1: float | None = None
    take_profit_2: float | None = None
    take_profit_3: float | None = None
    risk_reward_ratio: float | None = None
    position_sizing_estimate: dict[str, Any] = Field(default_factory=dict)
    market_trend: str
    market_structure: str
    indicator_evidence: list[str] = Field(default_factory=list)
    supporting_observations: list[EvidenceItem] = Field(default_factory=list)
    contradictory_observations: list[EvidenceItem] = Field(default_factory=list)
    invalidation_conditions: list[str] = Field(default_factory=list)
    alternative_scenario: str
    data_freshness: str
    confidence_and_uncertainty: str
    missing_information: list[str] = Field(default_factory=list)
    analysis_timestamp: datetime
    # Additional audit & provenance metadata
    evidence_summary_by_category: dict[str, int] = Field(default_factory=dict)
    ai_provider_used: str = "deterministic_local"
    screenshot_intelligence: ScreenshotIntelligenceResult | None = None


class DemoOrderRequest(BaseModel):
    """A paper order. ``quantity_lots`` is lots for currencies and units, shares, or coins elsewhere."""

    model_config = ConfigDict(allow_inf_nan=False)

    instrument: str = Field(min_length=1, max_length=32)
    side: OrderSide
    quantity_lots: float = Field(gt=0.0, le=10_000_000.0)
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


class BacktestRequest(BaseModel):
    instrument: str = "EURUSD"
    timeframe: str = "H1"
    strategy: Literal["ema_crossover", "rsi_mean_reversion", "breakout_atr"] = "ema_crossover"
    initial_capital: float = Field(default=10000.0, ge=100.0, le=10_000_000.0)
    risk_per_trade_pct: float = Field(default=0.01, gt=0.0, le=0.05)
    spread_pips: float = Field(default=1.2, ge=0.0, le=20.0)
    slippage_pips: float = Field(default=0.3, ge=0.0, le=10.0)
    commission_per_lot: float = Field(default=3.5, ge=0.0, le=50.0)
    in_sample_ratio: float = Field(default=0.7, ge=0.5, le=0.9)
    walk_forward_folds: int = Field(default=3, ge=2, le=6)


class BacktestMetrics(BaseModel):
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    net_profit: float
    return_pct: float
    max_drawdown_pct: float
    expectancy: float
    profit_factor: float
    sharpe_ratio: float
    sortino_ratio: float
    avg_trade_duration_bars: float
    exposure_pct: float


class BacktestReport(BaseModel):
    run_id: str
    instrument: str
    timeframe: str
    strategy: str
    in_sample: BacktestMetrics
    out_of_sample: BacktestMetrics
    walk_forward_folds: list[BacktestMetrics] = Field(default_factory=list)
    regime_breakdown: dict[str, int] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    disclaimer: str = (
        "Backtested results use historical/synthetic simulation data and explicit cost "
        "assumptions; they never guarantee future trading performance."
    )
    created_at: datetime
