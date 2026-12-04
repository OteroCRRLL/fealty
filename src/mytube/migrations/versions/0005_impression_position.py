"""Impression position, opened and replaced timestamps (stable feeds).

Revision ID: 0005_impression_position
Revises: 0004_feed
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_impression_position"
down_revision: str | None = "0004_feed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("impression") as batch:
        batch.add_column(sa.Column("position", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("opened_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("replaced_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("impression") as batch:
        batch.drop_column("replaced_at")
        batch.drop_column("opened_at")
        batch.drop_column("position")
