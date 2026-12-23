"""Initial v3.0.0 schema migration.

Revision ID: 0001_initial_v3
Revises:
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

from infrastructure.database.models import Base

revision = "0001_initial_v3"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
