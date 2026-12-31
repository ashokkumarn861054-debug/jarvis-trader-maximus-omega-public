"""News from official sources and from a person's own connections, and the state of each source.

Nothing in existing tables changes. Going back removes the two tables. The headlines are read again by themselves, but
which sources were switched off is lost.

Revision ID: 0006_news_sources
Revises: 0005_listings_and_quality
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_news_sources"
down_revision = "0005_listings_and_quality"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_stories",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("publisher", sa.String(length=120), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("summary", sa.String(length=600), nullable=True),
        sa.Column("url", sa.String(length=1000), nullable=True),
        sa.Column("nature", sa.String(length=24), nullable=False),
        sa.Column("confidence", sa.String(length=24), nullable=False),
        sa.Column("impact", sa.String(length=16), nullable=False),
        sa.Column("affects_json", sa.JSON(), nullable=False),
        sa.Column("tone", sa.Float(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("time_known", sa.Boolean(), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("earlier_title", sa.String(length=500), nullable=True),
        sa.Column("revised_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("same_as", sa.String(length=64), nullable=True),
        sa.Column("conflict_with", sa.String(length=64), nullable=True),
        sa.Column("doubt", sa.String(length=300), nullable=True),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("digest", name="uq_news_stories_digest"),
    )
    op.create_index("ix_news_stories_published", "news_stories", ["published_at"])
    op.create_index("ix_news_stories_user", "news_stories", ["user_id"])
    op.create_table(
        "news_sources",
        sa.Column("key", sa.String(length=32), nullable=False),
        sa.Column("is_on", sa.Boolean(), nullable=False),
        sa.Column("changed_by", sa.String(length=64), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tried_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(length=300), nullable=True),
        sa.Column("etag", sa.String(length=200), nullable=True),
        sa.Column("modified", sa.String(length=100), nullable=True),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("news_sources")
    op.drop_index("ix_news_stories_user", table_name="news_stories")
    op.drop_index("ix_news_stories_published", table_name="news_stories")
    op.drop_table("news_stories")
