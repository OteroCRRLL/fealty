"""Channel preferences (boost) and feed impressions.

Revision ID: 0004_feed
Revises: 0003_videos
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_feed"
down_revision: str | None = "0003_videos"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "channel_pref",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column(
            "channel_id",
            sa.String(64),
            sa.ForeignKey("channel.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("boosted", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "impression",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("feed_id", sa.String(32), nullable=False),
        sa.Column(
            "video_id",
            sa.String(32),
            sa.ForeignKey("video.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slot", sa.String(16), nullable=False),
        sa.Column("shown_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_impression_session", "impression", ["user_id", "session_id"])


def downgrade() -> None:
    op.drop_index("ix_impression_session", table_name="impression")
    op.drop_table("impression")
    op.drop_table("channel_pref")
