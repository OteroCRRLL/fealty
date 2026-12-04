"""Videos and per-channel catalog/RSS sync timestamps.

Revision ID: 0003_videos
Revises: 0002_channels_auth_quota
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_videos"
down_revision: str | None = "0002_channels_auth_quota"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("channel") as batch:
        batch.add_column(sa.Column("catalog_synced_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("rss_checked_at", sa.DateTime(), nullable=True))

    op.create_table(
        "video",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "channel_id",
            sa.String(64),
            sa.ForeignKey("channel.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime(), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("thumbnail_url", sa.String(500), nullable=True),
        sa.Column("view_count", sa.Integer(), nullable=True),
        sa.Column("embeddable", sa.Boolean(), nullable=False),
        sa.Column("live_content", sa.String(16), nullable=False),
        sa.Column("had_live_details", sa.Boolean(), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_video_channel_published", "video", ["channel_id", "published_at"])


def downgrade() -> None:
    op.drop_index("ix_video_channel_published", table_name="video")
    op.drop_table("video")
    with op.batch_alter_table("channel") as batch:
        batch.drop_column("rss_checked_at")
        batch.drop_column("catalog_synced_at")
