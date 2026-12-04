"""Like and comment counts of a video.

Revision ID: 0009_video_likes
Revises: 0008_impression_released
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_video_likes"
down_revision: str | None = "0008_impression_released"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("video") as batch:
        batch.add_column(sa.Column("like_count", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("comment_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("video") as batch:
        batch.drop_column("comment_count")
        batch.drop_column("like_count")
