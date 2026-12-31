"""Release 5.0: broker accounts, stored order intents, emergency stops, live authorizations, and limit versions.

Nothing in existing tables changes. Two things are worth knowing:

* Risk limits that a person had already set become version 1 of their limits, so the history starts with them.
* No row made here can turn on real-money trading. That needs the operator's setting and a fresh authorization by the
  owner, and an authorization ends when the application restarts.

Going back to the earlier release deletes the records of orders sent to brokers. Export them first.

Revision ID: 0003_release_5_0
Revises: 0002_release_4_4
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_release_5_0"
down_revision = "0002_release_4_4"
branch_labels = None
depends_on = None

#: Children before parents.
_TABLES = (
    "order_events",
    "broker_fills",
    "order_intents",
    "live_authorizations",
    "second_factors",
    "risk_limit_versions",
    "kill_switches",
    "broker_accounts",
    "account_snapshots",
)


def upgrade() -> None:
    _create_tables()
    _number_existing_limits()


def _create_tables() -> None:
    op.create_table(
        "account_snapshots",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("account_ref", sa.String(length=64), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("day", sa.String(length=10), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("opening", sa.Float(), nullable=False),
        sa.Column("equity", sa.Float(), nullable=False),
        sa.Column("peak", sa.Float(), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "account_ref", "epoch", "day", name="uq_account_snapshots_day"),
    )
    op.create_index("ix_account_snapshots_user_id", "account_snapshots", ["user_id"])
    op.create_table(
        "broker_accounts",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("account_hint", sa.String(length=24), nullable=False),
        sa.Column("account_hash", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("credentials_blob", sa.LargeBinary(), nullable=True),
        sa.Column("credentials_id", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("status_detail", sa.Text(), nullable=False),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by", sa.Text(), nullable=False),
        sa.Column("profile_json", sa.JSON(), nullable=False),
        sa.Column("balances_json", sa.JSON(), nullable=False),
        sa.Column("holdings_json", sa.JSON(), nullable=False),
        sa.Column("baseline_json", sa.JSON(), nullable=False),
        sa.Column("reconciled", sa.Boolean(), nullable=False),
        sa.Column("differences_json", sa.JSON(), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_broker_accounts_user_id", "broker_accounts", ["user_id"])
    op.create_table(
        "kill_switches",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("target", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("set_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_kill_switches_active", "kill_switches", ["user_id", "cleared_at"])
    op.create_index("ix_kill_switches_user_id", "kill_switches", ["user_id"])
    op.create_table(
        "risk_limit_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("limits_json", sa.JSON(), nullable=False),
        sa.Column("loosened_json", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "version", name="uq_risk_limit_versions"),
    )
    op.create_index("ix_risk_limit_versions_user_id", "risk_limit_versions", ["user_id"])
    op.create_table(
        "second_factors",
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("secret_blob", sa.LargeBinary(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_step", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "live_authorizations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("bounds_json", sa.JSON(), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("app_version", sa.String(length=32), nullable=False),
        sa.Column("process_id", sa.String(length=64), nullable=False),
        sa.Column("credentials_id", sa.String(length=32), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(length=120), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["broker_accounts.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_live_authorizations_account_id", "live_authorizations", ["account_id"])
    op.create_index("ix_live_authorizations_user_id", "live_authorizations", ["user_id"])
    op.create_table(
        "order_intents",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("client_ref", sa.String(length=32), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("strategy_tag", sa.String(length=64), nullable=True),
        sa.Column("instrument", sa.String(length=32), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("order_type", sa.String(length=16), nullable=False),
        sa.Column("product", sa.String(length=16), nullable=False),
        sa.Column("time_in_force", sa.String(length=8), nullable=False),
        sa.Column("quantity", sa.String(length=40), nullable=False),
        sa.Column("limit_price", sa.String(length=40), nullable=True),
        sa.Column("trigger_price", sa.String(length=40), nullable=True),
        sa.Column("stop_loss", sa.String(length=40), nullable=True),
        sa.Column("take_profit", sa.String(length=40), nullable=True),
        sa.Column("reduces", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("state_reason", sa.Text(), nullable=False),
        sa.Column("request_json", sa.JSON(), nullable=False),
        sa.Column("checks_json", sa.JSON(), nullable=False),
        sa.Column("preview_json", sa.JSON(), nullable=False),
        sa.Column("order_value", sa.String(length=40), nullable=True),
        sa.Column("account_value", sa.String(length=40), nullable=True),
        sa.Column("authorization_id", sa.String(length=64), nullable=True),
        sa.Column("limits_version", sa.Integer(), nullable=False),
        sa.Column("confirm_by", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("broker_order_id", sa.String(length=80), nullable=True),
        sa.Column("exchange_order_id", sa.String(length=80), nullable=True),
        sa.Column("filled_quantity", sa.String(length=40), nullable=False),
        sa.Column("average_price", sa.String(length=40), nullable=True),
        sa.Column("checks_made", sa.Integer(), nullable=False),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["broker_accounts.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_ref"),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_order_intents_key"),
    )
    op.create_index("ix_order_intents_account_id", "order_intents", ["account_id"])
    op.create_index("ix_order_intents_account_state", "order_intents", ["account_id", "state"])
    op.create_index("ix_order_intents_broker_order_id", "order_intents", ["broker_order_id"])
    op.create_index("ix_order_intents_state", "order_intents", ["state"])
    op.create_index("ix_order_intents_user_id", "order_intents", ["user_id"])
    op.create_table(
        "broker_fills",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("trade_id", sa.String(length=80), nullable=False),
        sa.Column("quantity", sa.String(length=40), nullable=False),
        sa.Column("price", sa.String(length=40), nullable=False),
        sa.Column("fee", sa.String(length=40), nullable=True),
        sa.Column("traded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["broker_accounts.id"]),
        sa.ForeignKeyConstraint(["order_id"], ["order_intents.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("account_id", "trade_id", name="uq_broker_fills_trade"),
    )
    op.create_index("ix_broker_fills_account_id", "broker_fills", ["account_id"])
    op.create_index("ix_broker_fills_order_id", "broker_fills", ["order_id"])
    op.create_index("ix_broker_fills_user_id", "broker_fills", ["user_id"])
    op.create_table(
        "order_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("from_state", sa.String(length=24), nullable=True),
        sa.Column("to_state", sa.String(length=24), nullable=True),
        sa.Column("detail_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["order_intents.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_events_order_id", "order_events", ["order_id"])
    op.create_index("ix_order_events_user_id", "order_events", ["user_id"])


def _number_existing_limits() -> None:
    settings = sa.table(
        "risk_settings",
        sa.column("user_id", sa.String()),
        sa.column("limits_json", sa.JSON()),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    versions = sa.table(
        "risk_limit_versions",
        sa.column("user_id", sa.String()),
        sa.column("version", sa.Integer()),
        sa.column("limits_json", sa.JSON()),
        sa.column("loosened_json", sa.JSON()),
        sa.column("reason", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    connection = op.get_bind()
    rows = connection.execute(sa.select(settings.c.user_id, settings.c.limits_json, settings.c.updated_at)).all()
    if rows:
        connection.execute(
            versions.insert(),
            [
                {
                    "user_id": user_id,
                    "version": 1,
                    "limits_json": limits,
                    "loosened_json": [],
                    "reason": "Set before limits had versions.",
                    "created_at": changed,
                }
                for user_id, limits, changed in rows
            ],
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_table(table)
