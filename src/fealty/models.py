"""ORM models. Every per-person row carries ``user_id`` (always 1 until multi-user)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from fealty.clock import utcnow
from fealty.db import Base

DEFAULT_USER_ID = 1


class Channel(Base):
    """A YouTube channel. Shared data: not tied to a user."""

    __tablename__ = "channel"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    thumbnail_url: Mapped[str | None] = mapped_column(String(500))
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    # Full catalog download (API). None = never done.
    catalog_synced_at: Mapped[datetime | None]
    # Last check for new uploads through the free RSS feed.
    rss_checked_at: Mapped[datetime | None]
    # Last read of the channels it features on its page (guest discovery).
    featured_checked_at: Mapped[datetime | None]
    # Last download of a guest channel's recent videos (not its full catalog).
    guest_videos_at: Mapped[datetime | None]
    # Last time title, description and picture were read from YouTube. YouTube's policies:
    # refresh or delete within 30 days (see retention.py).
    refreshed_at: Mapped[datetime | None]


class Video(Base):
    """A long-form video (from the channel's UULF playlist: no Shorts)."""

    __tablename__ = "video"
    __table_args__ = (
        Index("ix_video_channel_published", "channel_id", "published_at"),
        Index("ix_video_refreshed", "refreshed_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channel.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime]
    duration_seconds: Mapped[int | None]
    thumbnail_url: Mapped[str | None] = mapped_column(String(500))
    view_count: Mapped[int | None]
    # None when hidden by the creator or not downloaded yet (videos older than migration 0009).
    like_count: Mapped[int | None]
    comment_count: Mapped[int | None]
    embeddable: Mapped[bool] = mapped_column(default=True)
    # "none" | "live" | "upcoming" (YouTube's liveBroadcastContent).
    live_content: Mapped[str] = mapped_column(String(16), default="none")
    # True if it was ever a live stream or premiere (has liveStreamingDetails).
    had_live_details: Mapped[bool] = mapped_column(default=False)
    # False when YouTube no longer returns it (deleted or private).
    available: Mapped[bool] = mapped_column(default=True)
    # Last time its details were read from YouTube. YouTube's policies: refresh or delete
    # within 30 days (see retention.py). None = its YouTube data was deleted.
    refreshed_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Subscription(Base):
    """A user's subscription to a channel. Kept (inactive) after unsubscribing."""

    __tablename__ = "subscription"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[str] = mapped_column(
        ForeignKey("channel.id", ondelete="CASCADE"), primary_key=True
    )
    active: Mapped[bool] = mapped_column(default=True)
    subscribed_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    unsubscribed_at: Mapped[datetime | None]

    channel: Mapped[Channel] = relationship(lazy="joined")


class OAuthToken(Base):
    """Encrypted Google refresh token for a user."""

    __tablename__ = "oauth_token"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    refresh_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    scope: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_refresh_ok_at: Mapped[datetime | None]
    last_refresh_error: Mapped[str | None] = mapped_column(Text)
    last_refresh_error_at: Mapped[datetime | None]


class QuotaUsage(Base):
    """YouTube API units spent, per quota day (Pacific Time) and endpoint."""

    __tablename__ = "quota_usage"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD
    endpoint: Mapped[str] = mapped_column(String(64), primary_key=True)
    units: Mapped[int] = mapped_column(default=0)
    calls: Mapped[int] = mapped_column(default=0)


class SyncRun(Base):
    """One execution of a sync job, for the status page and diagnosis."""

    __tablename__ = "sync_run"
    __table_args__ = (Index("ix_sync_run_kind_started", "kind", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(default=DEFAULT_USER_ID)
    kind: Mapped[str] = mapped_column(String(32))
    trigger: Mapped[str] = mapped_column(String(16))  # "manual" | "schedule" | "login"
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|ok|error
    units: Mapped[int] = mapped_column(default=0)
    summary: Mapped[str | None] = mapped_column(Text)


class ChannelPref(Base):
    """A user's per-channel preferences."""

    __tablename__ = "channel_pref"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[str] = mapped_column(
        ForeignKey("channel.id", ondelete="CASCADE"), primary_key=True
    )
    # "I watch their new uploads regularly": extra weight in the fresh slots.
    boosted: Mapped[bool] = mapped_column(default=False)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Impression(Base):
    """A video shown in a feed. Used so a refresh doesn't repeat videos within a session."""

    __tablename__ = "impression"
    __table_args__ = (Index("ix_impression_session", "user_id", "session_id"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(default=DEFAULT_USER_ID)
    session_id: Mapped[str] = mapped_column(String(64))
    feed_id: Mapped[str] = mapped_column(String(32))
    video_id: Mapped[str] = mapped_column(ForeignKey("video.id", ondelete="CASCADE"))
    slot: Mapped[str] = mapped_column(String(16))  # "fresh" | "regular"
    shown_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Place in the feed grid (a replacement takes the place of the video it replaces).
    position: Mapped[int] = mapped_column(default=0)
    opened_at: Mapped[datetime | None]
    # Set when the video was opened and another one took its place in the same feed.
    replaced_at: Mapped[datetime | None]
    # Set when its feed was left by changing the session filters (not by Refresh): the video
    # counts as not shown, so it can come back in this session (unless it was opened).
    released_at: Mapped[datetime | None]


class VideoState(Base):
    """What a user did with a video. Only explicit actions and playback land here."""

    __tablename__ = "video_state"
    __table_args__ = (Index("ix_video_state_progress", "user_id", "progress_updated_at"),)

    user_id: Mapped[int] = mapped_column(primary_key=True)
    video_id: Mapped[str] = mapped_column(
        ForeignKey("video.id", ondelete="CASCADE"), primary_key=True
    )
    watched_at: Mapped[datetime | None]
    watched_source: Mapped[str | None] = mapped_column(String(16))  # "player" | "manual"
    vetoed_at: Mapped[datetime | None]
    later_at: Mapped[datetime | None]  # "Watch later"
    # Playback position in the in-app player, for "Continue watching".
    position_seconds: Mapped[int | None]
    progress_updated_at: Mapped[datetime | None]


class ChannelLink(Base):
    """A subscribed channel pointing at another channel: featured on its page or mentioned
    (link or @handle) in a video description. The raw signals behind guest discovery."""

    __tablename__ = "channel_link"

    source_channel_id: Mapped[str] = mapped_column(
        ForeignKey("channel.id", ondelete="CASCADE"), primary_key=True
    )
    # Not a foreign key: the target is usually a channel we know nothing else about.
    target_channel_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # "featured" | "mention"
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class HandleLookup(Base):
    """@handle -> channel id, so each handle is paid for (1 API unit) only once."""

    __tablename__ = "handle_lookup"

    handle: Mapped[str] = mapped_column(String(64), primary_key=True)
    channel_id: Mapped[str | None] = mapped_column(String(64))  # None = no such channel
    looked_up_at: Mapped[datetime] = mapped_column(default=utcnow)


class GuestPref(Base):
    """A user's history with a guest channel."""

    __tablename__ = "guest_pref"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # "Not interested": never suggest this channel again.
    dismissed_at: Mapped[datetime | None]
    # Feeds it was shown in since it was last opened (lowers its weight).
    shown_count: Mapped[int] = mapped_column(default=0)
    last_shown_at: Mapped[datetime | None]


class RemoteSession(Base):
    """A device signed in with the PIN (the phone). Only a hash of its cookie is stored."""

    __tablename__ = "remote_session"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
