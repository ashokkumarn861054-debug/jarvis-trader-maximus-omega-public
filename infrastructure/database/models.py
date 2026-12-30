"""SQLAlchemy 2.0 ORM models.

The schema is owned by the Alembic migrations in ``infrastructure/migrations``. A test compares these models
with a freshly migrated database, so a model change without a migration fails the build.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _utc_now() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware timestamps on every database.

    SQLite drops the offset and returns naive values. This type stores UTC and always returns aware
    datetimes, so comparisons never mix the two kinds.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Naive datetimes are not accepted; attach a time zone.")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class ExactDecimal(TypeDecorator[Decimal]):
    """Decimal numbers, stored as text. SQLite has no exact decimal type and would round them."""

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if not value.is_finite():
            raise ValueError("Only finite numbers can be stored.")
        return format(value, "f")

    def process_result_value(self, value: str | None, dialect: Dialect) -> Decimal | None:
        return None if value is None else Decimal(value)


class Base(DeclarativeBase):
    pass


class UserRecord(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="trader", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    session_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class ApiKeyRecord(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    scopes: Mapped[str] = mapped_column(String(255), default="read,analyze,demo", nullable=False)
    is_revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class UserPreferenceRecord(Base):
    __tablename__ = "user_preferences"

    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), primary_key=True)
    default_instrument: Mapped[str] = mapped_column(String(32), default="EURUSD", nullable=False)
    default_timeframe: Mapped[str] = mapped_column(String(16), default="H1", nullable=False)
    default_risk_pct: Mapped[float] = mapped_column(Float, default=0.01, nullable=False)
    watchlist_json: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["EURUSD", "GBPUSD", "USDJPY"])
    settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default="{}", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class RiskSettingsRecord(Base):
    """Per-user limits. The risk authority only honours values stricter than the platform policy."""

    __tablename__ = "risk_settings"

    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), primary_key=True)
    limits_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class ScreenshotRecord(Base):
    __tablename__ = "screenshots"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    storage_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class AnalysisRecord(Base):
    __tablename__ = "analyses"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    screenshot_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    instrument: Mapped[str] = mapped_column(String(32), index=True)
    timeframe: Mapped[str] = mapped_column(String(16))
    direction: Mapped[str] = mapped_column(String(16), index=True)
    report_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class DemoAccountRecord(Base):
    __tablename__ = "demo_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), unique=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    balance: Mapped[float] = mapped_column(Float, default=10000.0, nullable=False)
    equity: Mapped[float] = mapped_column(Float, default=10000.0, nullable=False)
    daily_realized_pnl: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    emergency_stop: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    starting_balance: Mapped[float] = mapped_column(Float, default=10000.0, server_default="10000", nullable=False)
    peak_equity: Mapped[float] = mapped_column(Float, default=10000.0, server_default="10000", nullable=False)
    trading_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    day_start_equity: Mapped[float | None] = mapped_column(Float, nullable=True)
    epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class DemoOrderRecord(Base):
    """A paper order and, once filled, the position it opened."""

    __tablename__ = "demo_orders"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_demo_orders_user_idempotency"),
        Index("ix_orders_user_status", "user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("demo_accounts.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    instrument: Mapped[str] = mapped_column(String(32), index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), default="MARKET", server_default="MARKET", nullable=False)
    quantity_lots: Mapped[float] = mapped_column(Float, nullable=False)
    initial_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    limit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    requested_price: Mapped[float] = mapped_column(Float, nullable=False)
    fill_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    spread_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    slippage_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    commission_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    stop_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    take_profit: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    realized_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    close_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    close_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    risk_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    data_class: Mapped[str | None] = mapped_column(String(24), nullable=True)
    strategy_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    analysis_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    account_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    #: Quantity the user asked to close while the market was shut. Closed at the next open.
    pending_close_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    close_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    #: Why automatic stops are paused, for example a price change that looks like a share split.
    hold_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Bars up to this moment have been checked for entries, stops, and targets.
    evaluated_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    filled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class PaperFillRecord(Base):
    """One execution. An order has an opening fill and one or more closing fills."""

    __tablename__ = "paper_fills"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), ForeignKey("demo_orders.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    reference_price: Mapped[float] = mapped_column(Float, nullable=False)
    fill_price: Mapped[float] = mapped_column(Float, nullable=False)
    commission: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    fx_rate: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    gross_pnl: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    price_source: Mapped[str] = mapped_column(String(64), nullable=False)
    data_class: Mapped[str] = mapped_column(String(24), nullable=False)
    quote_time: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class AccountLedgerRecord(Base):
    """Every change to a paper balance. The balance must equal the sum of its ledger."""

    __tablename__ = "account_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("demo_accounts.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    balance_after: Mapped[float] = mapped_column(Float, nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    #: When the event happened in the market. A stop hit overnight is booked in the morning but took effect then.
    effective_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class JournalEntryRecord(Base):
    """A user's own note, optionally about one paper order. Unlike the audit log it can be deleted."""

    __tablename__ = "journal_entries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    order_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("demo_orders.id"), nullable=True, index=True)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class MonitorRuleRecord(Base):
    __tablename__ = "monitor_rules"
    __table_args__ = (Index("ix_monitors_active", "is_active", "triggered"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    instrument: Mapped[str] = mapped_column(String(32), index=True)
    condition_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_price: Mapped[float] = mapped_column(Float, nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), default="H1", server_default="H1", nullable=False)
    #: 1 when the rule fires at or above its target, -1 at or below, 0 when the condition itself says which.
    direction: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    triggered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: Start of the current run of failed checks.
    failing_since: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    triggered_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class NotificationRecord(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    severity: Mapped[str] = mapped_column(String(16), default="info", nullable=False)
    category: Mapped[str] = mapped_column(String(32), default="general", server_default="general", nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class AuditLogRecord(Base):
    """Hash-chained, tamper-evident audit log.

    The partial unique index stops two writers from continuing the same entry. It covers new entries only,
    because a chain written by an older release may already contain a fork, and that history must stay as is.
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index(
            "uq_audit_logs_prev_hash",
            "prev_hash",
            unique=True,
            sqlite_where=text("hash_version >= 2"),
            postgresql_where=text("hash_version >= 2"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    hash_version: Mapped[int] = mapped_column(Integer, default=2, server_default="1", nullable=False)
    key_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class CandleRecord(Base):
    """Stored market data. One row per symbol, timeframe, source, and bar open time."""

    __tablename__ = "candles"
    __table_args__ = (
        UniqueConstraint("symbol", "timeframe", "source", "ts", name="uq_candles_bar"),
        Index("ix_candles_lookup", "symbol", "timeframe", "ts"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    data_class: Mapped[str] = mapped_column(String(24), nullable=False)
    ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class DatasetRecord(Base):
    """An imported file: what it covered, its checksum, and its quality report."""

    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    symbols: Mapped[int] = mapped_column(Integer, nullable=False)
    rows: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    first_ts: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_ts: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    quality_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class InstrumentMasterRecord(Base):
    """Listing details learned from exchange files, so a symbol can be resolved to its ISIN."""

    __tablename__ = "instrument_master"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    isin: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False)
    series: Mapped[str | None] = mapped_column(String(8), nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class ListingRecord(Base):
    """One line of an exchange's own list: a share, fund, trust, index, or future."""

    __tablename__ = "listings"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    exchange: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    segment: Mapped[str] = mapped_column(String(16), nullable=False)
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    isin: Mapped[str | None] = mapped_column(String(16), nullable=True)
    series: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    lot: Mapped[float] = mapped_column(Float, nullable=False)
    size: Mapped[float] = mapped_column(Float, nullable=False)
    tick: Mapped[float] = mapped_column(Float, nullable=False)
    expiry: Mapped[date | None] = mapped_column(Date, nullable=True)
    underlying: Mapped[str | None] = mapped_column(String(32), nullable=True)
    unit: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    seen_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class SetAsideRecord(Base):
    """A bar or a price that was not used, with its numbers, the reason, and what somebody decided about it."""

    __tablename__ = "prices_set_aside"
    __table_args__ = (
        UniqueConstraint("instrument", "timeframe", "source", "ts", name="uq_prices_set_aside"),
        Index("ix_prices_set_aside_found", "found_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    instrument: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Empty for the newest price, which belongs to no bar.
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    values_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[str] = mapped_column(String(300), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    found_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class StrategyVersionRecord(Base):
    """A saved strategy configuration. Versions are immutable; a change creates the next version."""

    __tablename__ = "strategy_versions"
    __table_args__ = (UniqueConstraint("user_id", "name", "version", name="uq_strategy_version"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    template_id: Mapped[str] = mapped_column(String(64), nullable=False)
    params_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str] = mapped_column(String(24), default="draft", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class ExperimentRecord(Base):
    """A research run with everything needed to repeat it."""

    __tablename__ = "experiments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    instrument: Mapped[str] = mapped_column(String(255), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    data_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    config_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    code_version: Mapped[str] = mapped_column(String(64), nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    is_real_data: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class DataSnapshotRecord(Base):
    """The exact prices an experiment used, so it can be repeated after the source has changed or gone."""

    __tablename__ = "data_snapshots"

    #: The fingerprint of the prices themselves, so the same prices are kept only once.
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    data_class: Mapped[str] = mapped_column(String(24), nullable=False)
    bars: Mapped[int] = mapped_column(Integer, nullable=False)
    first_ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: How the source described the prices: when they were fetched, whether they are adjusted, and its notes.
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    #: Compressed numbers: open times, then open, high, low, close, and volume.
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class HoldoutLookRecord(Base):
    """One look at data that was kept unseen. After enough looks the data is not unseen any more."""

    __tablename__ = "holdout_looks"
    __table_args__ = (Index("ix_holdout_looks_market", "user_id", "instrument", "timeframe"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), nullable=False)
    instrument: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    settings_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    experiment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    first_ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sharpe: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class StrategyTrialRecord(Base):
    """A saved strategy followed on prices that did not exist when the trial began."""

    __tablename__ = "strategy_trials"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    version_id: Mapped[str] = mapped_column(String(64), ForeignKey("strategy_versions.id"), index=True)
    #: The back-test that allowed the trial. Its assumptions apply here too.
    experiment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    instrument: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False)
    code_version: Mapped[str] = mapped_column(String(64), nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    #: What the back-test showed, to compare with.
    expected_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    #: Only bars that open after this moment count.
    counts_from_ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_ts: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bars: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    trades: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class ForecastRecord(Base):
    """A probabilistic forecast and, later, what happened. Used for calibration and drift."""

    __tablename__ = "forecasts"
    __table_args__ = (Index("ix_forecasts_due", "scored_at", "target_ts"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    instrument: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    made_at_ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_ts: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reference_price: Mapped[float] = mapped_column(Float, nullable=False)
    probability_up: Mapped[float] = mapped_column(Float, nullable=False)
    expected_return: Mapped[float] = mapped_column(Float, nullable=False)
    interval_low: Mapped[float] = mapped_column(Float, nullable=False)
    interval_high: Mapped[float] = mapped_column(Float, nullable=False)
    outcome_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    data_class: Mapped[str] = mapped_column(String(24), nullable=False)
    scored_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class AgentRunRecord(Base):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    instrument: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now, index=True)


class AIUsageRecord(Base):
    """One model call: tokens, cost, and outcome. The daily budget is enforced from this table."""

    __tablename__ = "ai_usage"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    day: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    task: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class NewsEventRecord(Base):
    """News or a scheduled economic event, with who supplied it and whether it was verified."""

    __tablename__ = "news_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="news", nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    classification: Mapped[str] = mapped_column(String(32), nullable=False)
    impact: Mapped[str] = mapped_column(String(16), nullable=False)
    affected_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    sentiment: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    dedupe_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    event_time: Mapped[datetime] = mapped_column(UTCDateTime, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class NewsStoryRecord(Base):
    """A headline or a company date from a source that was read, with where it came from and what is doubtful in it."""

    __tablename__ = "news_stories"
    __table_args__ = (
        UniqueConstraint("digest", name="uq_news_stories_digest"),
        Index("ix_news_stories_published", "published_at"),
        Index("ix_news_stories_user", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Set when it came through one person's own account or key. Nobody else sees it.
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), default="news", nullable=False)
    publisher: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(600), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    nature: Mapped[str] = mapped_column(String(24), nullable=False)
    confidence: Mapped[str] = mapped_column(String(24), nullable=False)
    impact: Mapped[str] = mapped_column(String(16), nullable=False)
    affects_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    #: From -1 to 1, or nothing when no word of the headline has a tone.
    tone: Mapped[float | None] = mapped_column(Float, nullable=True)
    published_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    time_known: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    earlier_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    revised_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    same_as: Mapped[str | None] = mapped_column(String(64), nullable=True)
    conflict_with: Mapped[str | None] = mapped_column(String(64), nullable=True)
    doubt: Mapped[str | None] = mapped_column(String(300), nullable=True)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)


class NewsSourceRecord(Base):
    """Whether an official source is read, and how the last readings went."""

    __tablename__ = "news_sources"

    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    is_on: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    changed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    tried_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    etag: Mapped[str | None] = mapped_column(String(200), nullable=True)
    modified: Mapped[str | None] = mapped_column(String(100), nullable=True)


class JobLeaseRecord(Base):
    """Makes each background job run in one process at a time, however many are deployed."""

    __tablename__ = "job_leases"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    last_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    last_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class SecondFactorRecord(Base):
    """A person's code generator for the second step. The secret is encrypted."""

    __tablename__ = "second_factors"

    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), primary_key=True)
    secret_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    #: Unset until the first correct code proves that the generator was set up.
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    #: The time step of the last code used, so that no code works twice.
    last_step: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class BrokerAccountRecord(Base):
    """An account at a broker. Whether it may trade is worked out each time and never stored here."""

    __tablename__ = "broker_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    #: The last characters of the account number, for the person to recognise it.
    account_hint: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    #: A keyed hash of the account number, to notice when a new sign-in belongs to another account.
    account_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="", nullable=False)
    credentials_blob: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    #: Changes whenever the credentials do. A live authorization is only good for the one it was given for.
    credentials_id: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    status_detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    token_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    verified_by: Mapped[str] = mapped_column(Text, default="", nullable=False)
    profile_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    balances_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    holdings_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    #: Quantities that were last agreed with the broker, and our own fills up to then.
    baseline_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    reconciled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    differences_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class LiveAuthorizationRecord(Base):
    """The owner's written permission to trade real money in one account, within bounds, for a limited time."""

    __tablename__ = "live_authorizations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("broker_accounts.id"), index=True)
    bounds_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    #: How the owner proved who they are: the password, or the password and a code.
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    app_version: Mapped[str] = mapped_column(String(32), nullable=False)
    #: The running program it was given to. A restart ends it.
    process_id: Mapped[str] = mapped_column(String(64), nullable=False)
    credentials_id: Mapped[str] = mapped_column(String(32), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)


class OrderIntentRecord(Base):
    """An order for a broker, stored before anything is sent, with every check it went through."""

    __tablename__ = "order_intents"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_order_intents_key"),
        Index("ix_order_intents_account_state", "account_id", "state"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("broker_accounts.id"), index=True)
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    mode: Mapped[str] = mapped_column(String(24), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Our own short name for the order. The broker keeps it, so the order can be found after a lost answer.
    client_ref: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    instrument: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False)
    product: Mapped[str] = mapped_column(String(16), nullable=False)
    time_in_force: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    #: The price actually sent. A market order leaves as a limit at the edge of its price collar.
    limit_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    trigger_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    stop_loss: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    take_profit: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    reduces: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    state: Mapped[str] = mapped_column(String(24), index=True, nullable=False)
    state_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    request_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    checks_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    preview_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    #: Value in the instrument's currency and in the account's, at the price sent.
    order_value: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    account_value: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    authorization_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    limits_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    confirm_by: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    exchange_order_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    filled_quantity: Mapped[Decimal] = mapped_column(ExactDecimal, default=Decimal(0), nullable=False)
    average_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    #: How often a lost answer has been looked up, and when to look again.
    checks_made: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class OrderEventRecord(Base):
    """One step in the life of a broker order. Rows are added and never changed."""

    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(64), ForeignKey("order_intents.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Who caused it: the person, the gateway, the broker, or the reconciler.
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    from_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    detail_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class BrokerFillRecord(Base):
    """A trade the broker reported for one of our orders. The broker's trade number makes a repeat harmless."""

    __tablename__ = "broker_fills"
    __table_args__ = (UniqueConstraint("account_id", "trade_id", name="uq_broker_fills_trade"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), ForeignKey("order_intents.id"), index=True)
    account_id: Mapped[str] = mapped_column(String(64), ForeignKey("broker_accounts.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    trade_id: Mapped[str] = mapped_column(String(80), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    fee: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    traded_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class KillSwitchRecord(Base):
    """An emergency stop. It blocks new orders while ``cleared_at`` is empty, and the row stays afterwards."""

    __tablename__ = "kill_switches"
    __table_args__ = (Index("ix_kill_switches_active", "user_id", "cleared_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    #: "server" for everyone on this server, "all" for one person, or one account or strategy.
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    target: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    set_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    cleared_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class RiskLimitVersionRecord(Base):
    """Every version of a person's own risk limits. A change adds a row."""

    __tablename__ = "risk_limit_versions"
    __table_args__ = (UniqueConstraint("user_id", "version", name="uq_risk_limit_versions"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    limits_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    #: Names of the limits that became looser. Loosening one needs the password.
    loosened_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


class AccountSnapshotRecord(Base):
    """What an account was worth, once a day: the equity curve, and the start of the day for the loss limit."""

    __tablename__ = "account_snapshots"
    __table_args__ = (UniqueConstraint("user_id", "account_ref", "epoch", "day", name="uq_account_snapshots_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), index=True)
    #: "paper" or the id of a broker account.
    account_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: The trading day in the account's own time zone.
    day: Mapped[str] = mapped_column(String(10), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The first and the latest value seen that day, and the highest ever seen by then.
    opening: Mapped[float] = mapped_column(Float, nullable=False)
    equity: Mapped[float] = mapped_column(Float, nullable=False)
    peak: Mapped[float] = mapped_column(Float, nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)
