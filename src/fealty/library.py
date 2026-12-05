"""The user's library: watched, vetoed, watch later and playback progress.

Nothing here feeds a learning algorithm: these are explicit actions (and the position of a
video the user is watching), used only to hide videos and to resume them.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from fealty.clock import Clock, utcnow
from fealty.config import PlayerSettings
from fealty.history_import import WatchedEntry
from fealty.models import DEFAULT_USER_ID, Channel, Subscription, Video, VideoState

log = logging.getLogger(__name__)

SOURCE_PLAYER = "player"
SOURCE_MANUAL = "manual"
# Marked watched by importing the YouTube history (Google Takeout); can be undone as a whole.
SOURCE_IMPORT = "import"
# Ids per query when importing (SQLite limits the number of parameters).
IMPORT_CHUNK = 500

# Player error codes meaning the video no longer exists or is private.
# https://developers.google.com/youtube/iframe_api_reference#onError
PLAYER_ERROR_NOT_FOUND = 100


class UnknownVideoError(LookupError):
    pass


@dataclass(frozen=True)
class LibraryItem:
    video_id: str
    title: str
    channel_id: str
    channel_title: str
    thumbnail_url: str | None
    published_at: datetime
    duration_seconds: int | None
    view_count: int | None
    position_seconds: int | None
    # When it entered the list (watched, vetoed, saved for later or last played).
    at: datetime | None
    watched: bool = False

    @property
    def progress(self) -> float:
        if not self.position_seconds or not self.duration_seconds:
            return 0.0
        return min(self.position_seconds / self.duration_seconds, 1.0)


@dataclass(frozen=True)
class ImportResult:
    in_file: int  # different videos in the history
    known: int  # of those, videos Fealty has (from your channels)
    marked: int  # newly marked watched


@dataclass(frozen=True)
class StateView:
    watched: bool
    vetoed: bool
    later: bool
    position_seconds: int | None


class LibraryService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: PlayerSettings,
        clock: Clock = utcnow,
        user_id: int = DEFAULT_USER_ID,
    ) -> None:
        self._sessions = session_factory
        self._settings = settings
        self._clock = clock
        self._user_id = user_id

    # --- reads ---------------------------------------------------------------------------

    def video(self, video_id: str) -> tuple[Video, str] | None:
        """The video and its channel title, if we know it."""
        with self._sessions() as s:
            row = s.execute(
                select(Video, Channel.title)
                .join(Channel, Channel.id == Video.channel_id)
                .where(Video.id == video_id)
            ).first()
            return (row[0], row[1]) if row else None

    def state(self, video_id: str) -> StateView:
        with self._sessions() as s:
            st = s.get(VideoState, (self._user_id, video_id))
            if st is None:
                return StateView(False, False, False, None)
            return StateView(
                watched=st.watched_at is not None,
                vetoed=st.vetoed_at is not None,
                later=st.later_at is not None,
                position_seconds=st.position_seconds,
            )

    def resume_at(self, video_id: str) -> int:
        """Second to start playing from: the saved position, unless it was just a peek."""
        st = self.state(video_id)
        if st.position_seconds and st.position_seconds >= self._settings.resume_min_seconds:
            return st.position_seconds
        return 0

    def hidden_ids(self) -> set[str]:
        """Videos that must not appear in the feed: watched or vetoed."""
        with self._sessions() as s:
            return set(
                s.scalars(
                    select(VideoState.video_id).where(
                        VideoState.user_id == self._user_id,
                        or_(VideoState.watched_at.is_not(None), VideoState.vetoed_at.is_not(None)),
                    )
                )
            )

    def continue_watching(self, limit: int | None = None) -> list[LibraryItem]:
        return self._list(
            VideoState.progress_updated_at,
            VideoState.position_seconds >= self._settings.resume_min_seconds,
            VideoState.watched_at.is_(None),
            VideoState.vetoed_at.is_(None),
            limit=limit,
        )

    def watch_later(self, limit: int | None = None) -> list[LibraryItem]:
        return self._list(
            VideoState.later_at,
            VideoState.later_at.is_not(None),
            VideoState.watched_at.is_(None),
            VideoState.vetoed_at.is_(None),
            limit=limit,
        )

    def watched(self, limit: int | None = None) -> list[LibraryItem]:
        return self._list(VideoState.watched_at, VideoState.watched_at.is_not(None), limit=limit)

    def vetoed(self, limit: int | None = None) -> list[LibraryItem]:
        return self._list(VideoState.vetoed_at, VideoState.vetoed_at.is_not(None), limit=limit)

    def newest(
        self, *, channel_id: str | None = None, page: int = 1, page_size: int = 48
    ) -> tuple[list[LibraryItem], bool]:
        """Uploads of subscribed channels, newest first (like YouTube's Subscriptions tab, no
        Shorts). Hidden videos are left out; watched ones are kept and marked. Returns the page
        and whether there is an older page."""
        page = max(page, 1)
        query = (
            select(Video, Channel.title, VideoState.position_seconds, VideoState.watched_at)
            .join(Subscription, Subscription.channel_id == Video.channel_id)
            .join(Channel, Channel.id == Video.channel_id)
            .outerjoin(
                VideoState,
                (VideoState.video_id == Video.id) & (VideoState.user_id == self._user_id),
            )
            .where(
                Subscription.user_id == self._user_id,
                Subscription.active.is_(True),
                Video.available.is_(True),
                Video.live_content == "none",
                VideoState.vetoed_at.is_(None),
            )
            .order_by(Video.published_at.desc(), Video.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
        )
        if channel_id:
            query = query.where(Video.channel_id == channel_id)
        with self._sessions() as s:
            rows = list(s.execute(query))
        items = [
            LibraryItem(
                video_id=video.id,
                title=video.title,
                channel_id=video.channel_id,
                channel_title=channel_title,
                thumbnail_url=video.thumbnail_url,
                published_at=video.published_at,
                duration_seconds=video.duration_seconds,
                view_count=video.view_count,
                position_seconds=position,
                at=None,
                watched=watched_at is not None,
            )
            for video, channel_title, position, watched_at in rows[:page_size]
        ]
        return items, len(rows) > page_size

    def _list(self, order_column, *conditions, limit: int | None) -> list[LibraryItem]:  # type: ignore[no-untyped-def]
        query = (
            select(Video, Channel.title, VideoState.position_seconds, order_column)
            .join(VideoState, VideoState.video_id == Video.id)
            .join(Channel, Channel.id == Video.channel_id)
            .where(VideoState.user_id == self._user_id, Video.available.is_(True), *conditions)
            .order_by(order_column.desc())
        )
        if limit:
            query = query.limit(limit)
        with self._sessions() as s:
            return [
                LibraryItem(
                    video_id=video.id,
                    title=video.title,
                    channel_id=video.channel_id,
                    channel_title=channel_title,
                    thumbnail_url=video.thumbnail_url,
                    published_at=video.published_at,
                    duration_seconds=video.duration_seconds,
                    view_count=video.view_count,
                    position_seconds=position,
                    at=at,
                )
                for video, channel_title, position, at in s.execute(query)
            ]

    # --- writes --------------------------------------------------------------------------

    def _edit(self, s: Session, video_id: str) -> VideoState:
        if s.get(Video, video_id) is None:
            raise UnknownVideoError(video_id)
        st = s.get(VideoState, (self._user_id, video_id))
        if st is None:
            st = VideoState(user_id=self._user_id, video_id=video_id)
            s.add(st)
        return st

    def set_watched(self, video_id: str, watched: bool, source: str = SOURCE_MANUAL) -> None:
        with self._sessions.begin() as s:
            st = self._edit(s, video_id)
            st.watched_at = self._clock() if watched else None
            st.watched_source = source if watched else None
            if not watched:
                st.position_seconds = None  # start over next time
        log.info(
            "video watched" if watched else "video unwatched",
            extra={"video_id": video_id, "source": source},
        )

    def import_watched(self, entries: Sequence[WatchedEntry]) -> ImportResult:
        """Mark the videos of an imported YouTube history as watched. Videos Fealty doesn't know
        (other channels) are skipped; ones already watched keep their date."""
        now = self._clock()
        known = marked = 0
        with self._sessions.begin() as s:
            for start in range(0, len(entries), IMPORT_CHUNK):
                chunk = {e.video_id: e.watched_at for e in entries[start : start + IMPORT_CHUNK]}
                ids = set(s.scalars(select(Video.id).where(Video.id.in_(chunk))))
                states = {
                    st.video_id: st
                    for st in s.scalars(
                        select(VideoState).where(
                            VideoState.user_id == self._user_id, VideoState.video_id.in_(ids)
                        )
                    )
                }
                known += len(ids)
                for video_id in ids:
                    st = states.get(video_id)
                    if st is None:
                        st = VideoState(user_id=self._user_id, video_id=video_id)
                        s.add(st)
                    if st.watched_at is None:
                        st.watched_at = chunk[video_id] or now
                        st.watched_source = SOURCE_IMPORT
                        marked += 1
        result = ImportResult(len(entries), known, marked)
        log.info(
            "history imported", extra={"in_file": len(entries), "known": known, "marked": marked}
        )
        return result

    def imported_count(self) -> int:
        with self._sessions() as s:
            return int(
                s.scalar(
                    select(func.count()).where(
                        VideoState.user_id == self._user_id,
                        VideoState.watched_source == SOURCE_IMPORT,
                    )
                )
                or 0
            )

    def undo_import(self) -> int:
        """Unmark every video marked watched by an import (not the ones you marked yourself)."""
        with self._sessions.begin() as s:
            rows = list(
                s.scalars(
                    select(VideoState).where(
                        VideoState.user_id == self._user_id,
                        VideoState.watched_source == SOURCE_IMPORT,
                    )
                )
            )
            for st in rows:
                st.watched_at = None
                st.watched_source = None
        log.info("history import undone", extra={"unmarked": len(rows)})
        return len(rows)

    def set_vetoed(self, video_id: str, vetoed: bool) -> None:
        with self._sessions.begin() as s:
            self._edit(s, video_id).vetoed_at = self._clock() if vetoed else None
        log.info("video vetoed" if vetoed else "video unvetoed", extra={"video_id": video_id})

    def set_later(self, video_id: str, later: bool) -> None:
        with self._sessions.begin() as s:
            self._edit(s, video_id).later_at = self._clock() if later else None
        log.info("watch later" if later else "watch later removed", extra={"video_id": video_id})

    def forget_progress(self, video_id: str) -> None:
        with self._sessions.begin() as s:
            st = self._edit(s, video_id)
            st.position_seconds = None
            st.progress_updated_at = None

    def save_progress(self, video_id: str, position: float, duration: float | None) -> bool:
        """Store the playback position. Returns True if the video now counts as watched."""
        position_s = max(int(position), 0)
        with self._sessions.begin() as s:
            st = self._edit(s, video_id)
            st.position_seconds = position_s
            st.progress_updated_at = self._clock()
            reached = bool(duration) and position / duration >= self._settings.watched_threshold
            newly_watched = reached and st.watched_at is None
            if newly_watched:
                st.watched_at = self._clock()
                st.watched_source = SOURCE_PLAYER
            video = s.get(Video, video_id)
            if video is not None and duration and not video.duration_seconds:
                video.duration_seconds = int(duration)
            watched = st.watched_at is not None
        if newly_watched:
            log.info("video watched", extra={"video_id": video_id, "source": SOURCE_PLAYER})
        return watched

    def report_player_error(self, video_id: str, code: int) -> None:
        """The embedded player failed. 'Not found' means deleted or private: hide it."""
        log.warning("player error", extra={"video_id": video_id, "code": code})
        if code != PLAYER_ERROR_NOT_FOUND:
            return
        with self._sessions.begin() as s:
            video = s.get(Video, video_id)
            if video is not None:
                video.available = False
        log.info("video marked unavailable", extra={"video_id": video_id})
