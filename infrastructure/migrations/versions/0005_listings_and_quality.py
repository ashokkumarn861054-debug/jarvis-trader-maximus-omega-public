"""The exchanges' own lists of instruments, prices that were set aside, and news sources.

Nothing in existing tables changes. Going back removes the new tables. The lists are fetched again by themselves, but
decisions about prices that were set aside are lost.

Revision ID: 0005_listings_and_quality
Revises: 0004_research_records
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_listings_and_quality"
down_revision = "0004_research_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "listings",
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("exchange", sa.String(length=8), nullable=False),
        sa.Column("segment", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=80), nullable=False),
        sa.Column("isin", sa.String(length=16), nullable=True),
        sa.Column("series", sa.String(length=8), nullable=False),
        sa.Column("lot", sa.Float(), nullable=False),
        sa.Column("size", sa.Float(), nullable=False),
        sa.Column("tick", sa.Float(), nullable=False),
        sa.Column("expiry", sa.Date(), nullable=True),
        sa.Column("underlying", sa.String(length=32), nullable=True),
        sa.Column("unit", sa.String(length=24), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("symbol"),
    )
    op.create_index("ix_listings_exchange", "listings", ["exchange"])
    op.create_table(
        "prices_set_aside",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("instrument", sa.String(length=32), nullable=False),
        sa.Column("timeframe", sa.String(length=8), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("ts", sa.BigInteger(), nullable=False),
        sa.Column("values_json", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("detail", sa.String(length=300), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(length=64), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instrument", "timeframe", "source", "ts", name="uq_prices_set_aside"),
    )
    op.create_index("ix_prices_set_aside_found", "prices_set_aside", ["found_at"])


def downgrade() -> None:
    op.drop_index("ix_prices_set_aside_found", table_name="prices_set_aside")
    op.drop_table("prices_set_aside")
    op.drop_index("ix_listings_exchange", table_name="listings")
    op.drop_table("listings")
