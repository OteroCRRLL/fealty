"""When each video and channel was last read from YouTube.

YouTube's developer policies (III.E.4) let an app keep public API data for at most 30 days
before refreshing or deleting it. Existing rows start from their last update.

Revision ID: 0010_refreshed_at
Revises: 0009_video_likes
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_refreshed_at"
down_revision: str | None = "0009_video_likes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("video") as batch:
        batch.add_column(sa.Column("refreshed_at", sa.DateTime(), nullable=True))
        batch.create_index("ix_video_refreshed", ["refreshed_at"])
    with op.batch_alter_table("channel") as batch:
        batch.add_column(sa.Column("refreshed_at", sa.DateTime(), nullable=True))
    op.execute("UPDATE video SET refreshed_at = updated_at")
    op.execute("UPDATE channel SET refreshed_at = updated_at")


def downgrade() -> None:
    with op.batch_alter_table("channel") as batch:
        batch.drop_column("refreshed_at")
    with op.batch_alter_table("video") as batch:
        batch.drop_index("ix_video_refreshed")
        batch.drop_column("refreshed_at")
