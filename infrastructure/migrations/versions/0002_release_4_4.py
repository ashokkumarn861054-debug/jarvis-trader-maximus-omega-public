"""Release 4.4: account ledger, fills, stored market data, research records, and signed audit entries.

Existing rows are kept. Three things are worth knowing when reading old data:

* Every paper order placed before this release was priced by a formula, not by a market feed. Those rows are
  marked ``simulated`` with the source ``legacy_synthetic_feed`` so they are never mistaken for market results.
* Each existing account gets one opening ledger entry equal to its current balance, because the ledger did not
  exist before. The balance itself does not change.
* Old audit entries keep hash version 1 and still verify. New entries are version 2 and signed.

Revision ID: 0002_release_4_4
Revises: 0001_initial_v3
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_release_4_4"
down_revision = "0001_initial_v3"
branch_labels = None
depends_on = None

_NAMING = {"uq": "uq_%(table_name)s_%(column_0_name)s"}


def upgrade() -> None:
    _alter_existing_tables()
    _create_new_tables()
    _label_existing_rows()


def _alter_existing_tables() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("session_version", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("user_preferences") as batch:
        batch.add_column(sa.Column("settings_json", sa.JSON(), server_default="{}", nullable=False))
    with op.batch_alter_table("notifications") as batch:
        batch.add_column(sa.Column("category", sa.String(length=32), server_default="general", nullable=False))
    with op.batch_alter_table("monitor_rules") as batch:
        batch.add_column(sa.Column("timeframe", sa.String(length=8), server_default="H1", nullable=False))
        batch.add_column(sa.Column("direction", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("last_error", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("failing_since", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("demo_accounts") as batch:
        batch.add_column(sa.Column("starting_balance", sa.Float(), server_default="10000", nullable=False))
        batch.add_column(sa.Column("peak_equity", sa.Float(), server_default="10000", nullable=False))
        batch.add_column(sa.Column("trading_day", sa.String(length=10), nullable=True))
        batch.add_column(sa.Column("day_start_equity", sa.Float(), nullable=True))
        batch.add_column(sa.Column("epoch", sa.Integer(), server_default="0", nullable=False))
    with op.batch_alter_table("audit_logs") as batch:
        batch.add_column(sa.Column("hash_version", sa.Integer(), server_default="1", nullable=False))
        batch.add_column(sa.Column("key_id", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("signature", sa.String(length=64), nullable=True))
    op.create_index(
        "uq_audit_logs_prev_hash",
        "audit_logs",
        ["prev_hash"],
        unique=True,
        sqlite_where=sa.text("hash_version >= 2"),
        postgresql_where=sa.text("hash_version >= 2"),
    )

    # The old constraint made an order's retry key unique across every user, so one user could block another.
    old_constraint = (
        "demo_orders_idempotency_key_key"
        if op.get_bind().dialect.name == "postgresql"
        else "uq_demo_orders_idempotency_key"
    )
    with op.batch_alter_table("demo_orders", naming_convention=_NAMING) as batch:
        batch.drop_constraint(old_constraint, type_="unique")
        batch.add_column(sa.Column("request_hash", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("order_type", sa.String(length=16), server_default="MARKET", nullable=False))
        batch.add_column(sa.Column("initial_quantity", sa.Float(), nullable=True))
        batch.add_column(sa.Column("limit_price", sa.Float(), nullable=True))
        batch.add_column(sa.Column("stop_price", sa.Float(), nullable=True))
        batch.add_column(sa.Column("close_price", sa.Float(), nullable=True))
        batch.add_column(sa.Column("close_reason", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("risk_amount", sa.Float(), nullable=True))
        batch.add_column(sa.Column("price_source", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("data_class", sa.String(length=24), nullable=True))
        batch.add_column(sa.Column("strategy_tag", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("analysis_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("account_epoch", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("pending_close_quantity", sa.Float(), nullable=True))
        batch.add_column(sa.Column("close_requested_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("hold_reason", sa.Text(), nullable=True))
        batch.add_column(sa.Column("evaluated_until", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_unique_constraint("uq_demo_orders_user_idempotency", ["user_id", "idempotency_key"])


def _create_new_tables() -> None:
    op.create_table(
        "ai_usage",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("day", sa.String(length=10), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("task", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ai_usage_day", "ai_usage", ["day"])
    op.create_index("ix_ai_usage_user_id", "ai_usage", ["user_id"])
    op.create_table(
        "candles",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("timeframe", sa.String(length=8), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("data_class", sa.String(length=24), nullable=False),
        sa.Column("ts", sa.BigInteger(), nullable=False),
        sa.Column("open", sa.Float(), nullable=False),
        sa.Column("high", sa.Float(), nullable=False),
        sa.Column("low", sa.Float(), nullable=False),
        sa.Column("close", sa.Float(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("symbol", "timeframe", "source", "ts", name="uq_candles_bar"),
    )
    op.create_index("ix_candles_lookup", "candles", ["symbol", "timeframe", "ts"])
    op.create_table(
        "instrument_master",
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("isin", sa.String(length=16), nullable=True),
        sa.Column("exchange", sa.String(length=16), nullable=False),
        sa.Column("series", sa.String(length=8), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("symbol"),
    )
    op.create_index("ix_instrument_master_isin", "instrument_master", ["isin"])
    op.create_table(
        "job_leases",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("owner", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(length=24), nullable=True),
        sa.Column("last_detail", sa.Text(), nullable=True),
        sa.Column("run_count", sa.Integer(), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )
    op.create_table(
        "news_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("source", sa.String(length=120), nullable=False),
        sa.Column("url", sa.String(length=1000), nullable=True),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.Column("impact", sa.String(length=16), nullable=False),
        sa.Column("affected_json", sa.JSON(), nullable=False),
        sa.Column("sentiment", sa.Float(), nullable=False),
        sa.Column("dedupe_hash", sa.String(length=64), nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_news_events_dedupe_hash", "news_events", ["dedupe_hash"])
    op.create_index("ix_news_events_event_time", "news_events", ["event_time"])
    op.create_index("ix_news_events_user_id", "news_events", ["user_id"])
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("instrument", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_runs_agent_id", "agent_runs", ["agent_id"])
    op.create_index("ix_agent_runs_created_at", "agent_runs", ["created_at"])
    op.create_index("ix_agent_runs_session_id", "agent_runs", ["session_id"])
    op.create_index("ix_agent_runs_user_id", "agent_runs", ["user_id"])
    op.create_table(
        "datasets",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("timeframe", sa.String(length=8), nullable=False),
        sa.Column("symbols", sa.Integer(), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("first_ts", sa.BigInteger(), nullable=True),
        sa.Column("last_ts", sa.BigInteger(), nullable=True),
        sa.Column("quality_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_datasets_sha256", "datasets", ["sha256"])
    op.create_index("ix_datasets_user_id", "datasets", ["user_id"])
    op.create_table(
        "experiments",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("strategy", sa.String(length=64), nullable=False),
        sa.Column("instrument", sa.String(length=255), nullable=False),
        sa.Column("timeframe", sa.String(length=8), nullable=False),
        sa.Column("data_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("config_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("code_version", sa.String(length=64), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column("is_real_data", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_experiments_config_fingerprint", "experiments", ["config_fingerprint"])
    op.create_index("ix_experiments_user_id", "experiments", ["user_id"])
    op.create_table(
        "forecasts",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("instrument", sa.String(length=32), nullable=False),
        sa.Column("timeframe", sa.String(length=8), nullable=False),
        sa.Column("made_at_ts", sa.BigInteger(), nullable=False),
        sa.Column("target_ts", sa.BigInteger(), nullable=False),
        sa.Column("reference_price", sa.Float(), nullable=False),
        sa.Column("probability_up", sa.Float(), nullable=False),
        sa.Column("expected_return", sa.Float(), nullable=False),
        sa.Column("interval_low", sa.Float(), nullable=False),
        sa.Column("interval_high", sa.Float(), nullable=False),
        sa.Column("outcome_price", sa.Float(), nullable=True),
        sa.Column("data_class", sa.String(length=24), nullable=False),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_forecasts_due", "forecasts", ["scored_at", "target_ts"])
    op.create_index("ix_forecasts_user_id", "forecasts", ["user_id"])
    op.create_table(
        "risk_settings",
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("limits_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "strategy_versions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("template_id", sa.String(length=64), nullable=False),
        sa.Column("params_json", sa.JSON(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "name", "version", name="uq_strategy_version"),
    )
    op.create_index("ix_strategy_versions_user_id", "strategy_versions", ["user_id"])
    op.create_table(
        "account_ledger",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("balance_after", sa.Float(), nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=True),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["demo_accounts.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_account_ledger_account_id", "account_ledger", ["account_id"])
    op.create_index("ix_account_ledger_order_id", "account_ledger", ["order_id"])
    op.create_index("ix_account_ledger_user_id", "account_ledger", ["user_id"])
    op.create_table(
        "paper_fills",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("quantity", sa.Float(), nullable=False),
        sa.Column("reference_price", sa.Float(), nullable=False),
        sa.Column("fill_price", sa.Float(), nullable=False),
        sa.Column("commission", sa.Float(), nullable=False),
        sa.Column("fx_rate", sa.Float(), nullable=False),
        sa.Column("gross_pnl", sa.Float(), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("price_source", sa.String(length=64), nullable=False),
        sa.Column("data_class", sa.String(length=24), nullable=False),
        sa.Column("quote_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["demo_orders.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_paper_fills_order_id", "paper_fills", ["order_id"])
    op.create_index("ix_paper_fills_user_id", "paper_fills", ["user_id"])

    op.create_table(
        "journal_entries",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=True),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["order_id"], ["demo_orders.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_journal_entries_order_id", "journal_entries", ["order_id"])
    op.create_index("ix_journal_entries_user_id", "journal_entries", ["user_id"])


def _label_existing_rows() -> None:
    op.execute(
        "UPDATE demo_orders SET price_source = 'legacy_synthetic_feed', data_class = 'simulated', "
        "initial_quantity = quantity_lots WHERE price_source IS NULL"
    )
    op.execute("UPDATE demo_orders SET filled_at = created_at WHERE fill_price IS NOT NULL AND filled_at IS NULL")
    op.execute(
        "UPDATE demo_accounts SET starting_balance = balance, "
        "peak_equity = CASE WHEN equity > balance THEN equity ELSE balance END"
    )
    op.execute(
        "INSERT INTO account_ledger "
        "(account_id, user_id, epoch, kind, amount, balance_after, effective_at, created_at) "
        "SELECT id, user_id, 0, 'opening_balance', balance, balance, updated_at, updated_at FROM demo_accounts"
    )


def downgrade() -> None:
    """Return to the old schema. The new tables and their contents are dropped, so take a backup first."""
    op.drop_table("journal_entries")
    op.drop_table("paper_fills")
    op.drop_table("account_ledger")
    op.drop_table("strategy_versions")
    op.drop_table("risk_settings")
    op.drop_table("forecasts")
    op.drop_table("experiments")
    op.drop_table("datasets")
    op.drop_table("agent_runs")
    op.drop_table("news_events")
    op.drop_table("job_leases")
    op.drop_table("instrument_master")
    op.drop_table("candles")
    op.drop_table("ai_usage")
    with op.batch_alter_table("demo_orders", naming_convention=_NAMING) as batch:
        batch.drop_constraint("uq_demo_orders_user_idempotency", type_="unique")
        for column in (
            "filled_at",
            "expires_at",
            "evaluated_until",
            "hold_reason",
            "close_requested_at",
            "pending_close_quantity",
            "account_epoch",
            "analysis_id",
            "strategy_tag",
            "data_class",
            "price_source",
            "risk_amount",
            "close_reason",
            "close_price",
            "stop_price",
            "limit_price",
            "initial_quantity",
            "order_type",
            "request_hash",
        ):
            batch.drop_column(column)
        batch.create_unique_constraint(
            "demo_orders_idempotency_key_key"
            if op.get_bind().dialect.name == "postgresql"
            else "uq_demo_orders_idempotency_key",
            ["idempotency_key"],
        )
    op.drop_index("uq_audit_logs_prev_hash", table_name="audit_logs")
    for table, columns in (
        ("audit_logs", ("signature", "key_id", "hash_version")),
        ("demo_accounts", ("epoch", "day_start_equity", "trading_day", "peak_equity", "starting_balance")),
        ("monitor_rules", ("failing_since", "last_error", "direction", "timeframe")),
        ("notifications", ("category",)),
        ("user_preferences", ("settings_json",)),
        ("api_keys", ("last_used_at", "expires_at")),
        ("users", ("last_login_at", "session_version")),
    ):
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.drop_column(column)
