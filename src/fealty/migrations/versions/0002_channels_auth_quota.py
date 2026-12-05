"""Channels, subscriptions, OAuth token, quota usage and sync runs.

Revision ID: 0002_channels_auth_quota
Revises: 0001_baseline
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_channels_auth_quota"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "channel",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("thumbnail_url", sa.String(500), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "subscription",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column(
            "channel_id",
            sa.String(64),
            sa.ForeignKey("channel.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("subscribed_at", sa.DateTime(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("unsubscribed_at", sa.DateTime(), nullable=True),
    )
    op.create_table(
        "oauth_token",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column("refresh_token_enc", sa.LargeBinary(), nullable=False),
        sa.Column("scope", sa.String(500), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_refresh_ok_at", sa.DateTime(), nullable=True),
        sa.Column("last_refresh_error", sa.Text(), nullable=True),
        sa.Column("last_refresh_error_at", sa.DateTime(), nullable=True),
    )
    op.create_table(
        "quota_usage",
        sa.Column("day", sa.String(10), primary_key=True),
        sa.Column("endpoint", sa.String(64), primary_key=True),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
    )
    op.create_table(
        "sync_run",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
    )
    op.create_index("ix_sync_run_kind_started", "sync_run", ["kind", "started_at"])


def downgrade() -> None:
    op.drop_index("ix_sync_run_kind_started", table_name="sync_run")
    op.drop_table("sync_run")
    op.drop_table("quota_usage")
    op.drop_table("oauth_token")
    op.drop_table("subscription")
    op.drop_table("channel")
