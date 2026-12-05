"""Guest discovery: channel links, handle lookups, guest preferences.

Revision ID: 0007_guests
Revises: 0006_video_state
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_guests"
down_revision: str | None = "0006_video_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("channel") as batch:
        batch.add_column(sa.Column("featured_checked_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("guest_videos_at", sa.DateTime(), nullable=True))
    op.create_table(
        "channel_link",
        sa.Column(
            "source_channel_id",
            sa.String(64),
            sa.ForeignKey("channel.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("target_channel_id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "handle_lookup",
        sa.Column("handle", sa.String(64), primary_key=True),
        sa.Column("channel_id", sa.String(64), nullable=True),
        sa.Column("looked_up_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "guest_pref",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column("channel_id", sa.String(64), primary_key=True),
        sa.Column("dismissed_at", sa.DateTime(), nullable=True),
        sa.Column("shown_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_shown_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("guest_pref")
    op.drop_table("handle_lookup")
    op.drop_table("channel_link")
    with op.batch_alter_table("channel") as batch:
        batch.drop_column("guest_videos_at")
        batch.drop_column("featured_checked_at")
