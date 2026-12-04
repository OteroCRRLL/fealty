"""Per-user video state: watched, vetoed, watch later, playback position.

Revision ID: 0006_video_state
Revises: 0005_impression_position
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_video_state"
down_revision: str | None = "0005_impression_position"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "video_state",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column(
            "video_id",
            sa.String(32),
            sa.ForeignKey("video.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("watched_at", sa.DateTime(), nullable=True),
        sa.Column("watched_source", sa.String(16), nullable=True),
        sa.Column("vetoed_at", sa.DateTime(), nullable=True),
        sa.Column("later_at", sa.DateTime(), nullable=True),
        sa.Column("position_seconds", sa.Integer(), nullable=True),
        sa.Column("progress_updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_video_state_progress", "video_state", ["user_id", "progress_updated_at"])


def downgrade() -> None:
    op.drop_index("ix_video_state_progress", table_name="video_state")
    op.drop_table("video_state")
