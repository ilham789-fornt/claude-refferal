from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import LinkStatus, Platform, ReferralMatch, SocialPost


class ReferralStorage:
    """SQLite persistence for seen posts/referrals, link statuses, subscribers, and state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = asyncio.Lock()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_sync(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS seen_matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    referral_url TEXT NOT NULL,
                    author TEXT NOT NULL,
                    snippet TEXT NOT NULL,
                    source_context TEXT NOT NULL DEFAULT '',
                    found_at TEXT NOT NULL,
                    link_status TEXT NOT NULL DEFAULT 'unknown',
                    status_reason TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_seen_platform_post_ref
                    ON seen_matches (platform, post_url, referral_url);
                CREATE INDEX IF NOT EXISTS idx_seen_referral_url
                    ON seen_matches (referral_url);

                CREATE TABLE IF NOT EXISTS seen_posts (
                    platform TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    outcome TEXT NOT NULL DEFAULT 'checked',
                    checked_at TEXT NOT NULL,
                    PRIMARY KEY (platform, post_url)
                );

                CREATE TABLE IF NOT EXISTS subscribers (
                    chat_id INTEGER PRIMARY KEY,
                    added_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            # Safe migration for DBs created before link_status columns existed
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(seen_matches)").fetchall()
            }
            if "link_status" not in existing_cols:
                conn.execute(
                    "ALTER TABLE seen_matches ADD COLUMN link_status TEXT NOT NULL DEFAULT 'unknown'"
                )
            if "status_reason" not in existing_cols:
                conn.execute(
                    "ALTER TABLE seen_matches ADD COLUMN status_reason TEXT NOT NULL DEFAULT ''"
                )
            if "last_checked_at" not in existing_cols:
                conn.execute(
                    "ALTER TABLE seen_matches ADD COLUMN last_checked_at TEXT"
                )
            conn.commit()

    async def init(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self.init_sync)

    @staticmethod
    def _row_to_match(row: sqlite3.Row) -> ReferralMatch:
        status_raw = row["link_status"] if "link_status" in row.keys() else "unknown"
        try:
            link_status = LinkStatus(status_raw)
        except ValueError:
            link_status = LinkStatus.UNKNOWN

        last_checked_raw = row["last_checked_at"] if "last_checked_at" in row.keys() else None
        last_checked_at = (
            datetime.fromisoformat(last_checked_raw) if last_checked_raw else None
        )
        return ReferralMatch(
            id=int(row["id"]),
            platform=Platform(row["platform"]),
            post_id=row["post_id"],
            post_url=row["post_url"],
            referral_url=row["referral_url"],
            author=row["author"],
            snippet=row["snippet"],
            source_context=row["source_context"],
            found_at=datetime.fromisoformat(row["found_at"]),
            link_status=link_status,
            status_reason=row["status_reason"] or "",
            last_checked_at=last_checked_at,
        )

    def _is_duplicate_sync(self, match: ReferralMatch, dedup_by_referral_url: bool) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_matches WHERE platform = ? AND post_url = ? AND referral_url = ? LIMIT 1",
                (match.platform.value, match.post_url, match.referral_url),
            ).fetchone()
            if row:
                return True
            if dedup_by_referral_url:
                row_ref = conn.execute(
                    "SELECT 1 FROM seen_matches WHERE referral_url = ? LIMIT 1",
                    (match.referral_url,),
                ).fetchone()
                if row_ref:
                    return True
        return False

    def _save_match_sync(self, match: ReferralMatch, dedup_by_referral_url: bool) -> bool:
        if self._is_duplicate_sync(match, dedup_by_referral_url):
            return False
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO seen_matches
                (platform, post_id, post_url, referral_url, author, snippet, source_context, found_at, link_status, status_reason, last_checked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    match.platform.value,
                    match.post_id,
                    match.post_url,
                    match.referral_url,
                    match.author,
                    match.snippet,
                    match.source_context,
                    match.found_at.isoformat(),
                    match.link_status.value,
                    match.status_reason,
                    match.last_checked_at.isoformat() if match.last_checked_at else None,
                ),
            )
            conn.commit()
            if cur.lastrowid:
                match.id = int(cur.lastrowid)
        return True

    async def is_duplicate(
        self, match: ReferralMatch, dedup_by_referral_url: bool = True
    ) -> bool:
        async with self._lock:
            return await asyncio.to_thread(
                self._is_duplicate_sync, match, dedup_by_referral_url
            )

    async def record_if_new(
        self, match: ReferralMatch, dedup_by_referral_url: bool = True
    ) -> bool:
        """Store match and return True if it was not seen before."""
        async with self._lock:
            return await asyncio.to_thread(
                self._save_match_sync, match, dedup_by_referral_url
            )

    def _filter_unseen_posts_sync(self, posts: list[SocialPost]) -> list[SocialPost]:
        if not posts:
            return []
        known: set[tuple[str, str]] = set()
        by_platform: dict[str, list[str]] = {}
        for p in posts:
            by_platform.setdefault(p.platform.value, []).append(p.post_url)

        with self._connect() as conn:
            for plat, urls in by_platform.items():
                unique_urls = list(dict.fromkeys(urls))
                for i in range(0, len(unique_urls), 100):
                    chunk = unique_urls[i : i + 100]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT post_url FROM seen_posts WHERE platform = ? AND post_url IN ({placeholders})",
                        [plat, *chunk],
                    ).fetchall()
                    for row in rows:
                        known.add((plat, str(row["post_url"])))
        return [p for p in posts if (p.platform.value, p.post_url) not in known]

    async def filter_unseen_posts(self, posts: list[SocialPost]) -> list[SocialPost]:
        """Return only posts that have not been checked before."""
        async with self._lock:
            return await asyncio.to_thread(self._filter_unseen_posts_sync, posts)

    def _mark_posts_seen_sync(self, items: list[tuple[Platform, str, str]]) -> None:
        if not items:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO seen_posts (platform, post_url, outcome, checked_at)
                VALUES (?, ?, ?, ?)
                """,
                [(plat.value, url, outcome, now_iso) for plat, url, outcome in items],
            )
            conn.commit()

    async def mark_posts_seen(self, items: list[tuple[Platform, str, str]]) -> None:
        """Persist checked posts so posts with invalid/no referral links are never re-checked."""
        async with self._lock:
            await asyncio.to_thread(self._mark_posts_seen_sync, items)

    def _update_link_status_sync(
        self,
        match_id: int,
        status: LinkStatus,
        reason: str,
        checked_at: datetime,
    ) -> ReferralMatch | None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE seen_matches
                SET link_status = ?, status_reason = ?, last_checked_at = ?
                WHERE id = ?
                """,
                (status.value, reason, checked_at.isoformat(), match_id),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM seen_matches WHERE id = ?", (match_id,)
            ).fetchone()
        return self._row_to_match(row) if row else None

    async def update_link_status(
        self,
        match_id: int,
        status: LinkStatus,
        reason: str = "",
        checked_at: datetime | None = None,
    ) -> ReferralMatch | None:
        ts = checked_at or datetime.now(timezone.utc)
        async with self._lock:
            return await asyncio.to_thread(
                self._update_link_status_sync, match_id, status, reason, ts
            )

    def _get_match_by_id_sync(self, match_id: int) -> ReferralMatch | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM seen_matches WHERE id = ?", (match_id,)
            ).fetchone()
        return self._row_to_match(row) if row else None

    async def get_match_by_id(self, match_id: int) -> ReferralMatch | None:
        async with self._lock:
            return await asyncio.to_thread(self._get_match_by_id_sync, match_id)

    def _list_matches_by_status_sync(
        self, status: LinkStatus | None = None, limit: int = 50
    ) -> list[ReferralMatch]:
        with self._connect() as conn:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM seen_matches WHERE link_status = ? ORDER BY id DESC LIMIT ?",
                    (status.value, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM seen_matches ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_match(row) for row in rows]

    async def list_matches_by_status(
        self, status: LinkStatus | None = None, limit: int = 50
    ) -> list[ReferralMatch]:
        async with self._lock:
            return await asyncio.to_thread(
                self._list_matches_by_status_sync, status, limit
            )

    def _list_links_for_recheck_sync(
        self, limit: int = 5, stale_seconds: int = 300
    ) -> list[ReferralMatch]:
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM seen_matches
                WHERE link_status IN ('available', 'unknown')
                  AND (last_checked_at IS NULL OR last_checked_at <= ?)
                ORDER BY COALESCE(last_checked_at, '') ASC, id DESC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()
        return [self._row_to_match(row) for row in rows]

    async def list_links_for_recheck(
        self, limit: int = 5, stale_seconds: int = 300
    ) -> list[ReferralMatch]:
        async with self._lock:
            return await asyncio.to_thread(
                self._list_links_for_recheck_sync, limit, stale_seconds
            )

    def _add_subscriber_sync(self, chat_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO subscribers (chat_id, added_at) VALUES (?, ?)",
                (chat_id, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()

    async def add_subscriber(self, chat_id: int) -> None:
        async with self._lock:
            await asyncio.to_thread(self._add_subscriber_sync, chat_id)

    def _list_subscribers_sync(self) -> list[int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT chat_id FROM subscribers ORDER BY added_at ASC").fetchall()
            return [int(r["chat_id"]) for r in rows]

    async def list_subscribers(self) -> list[int]:
        async with self._lock:
            return await asyncio.to_thread(self._list_subscribers_sync)

    async def recent_matches(self, limit: int = 5) -> list[ReferralMatch]:
        return await self.list_matches_by_status(status=None, limit=limit)

    def _get_stats_sync(self) -> dict[str, int]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) AS cnt FROM seen_matches").fetchone()["cnt"]
            by_platform = conn.execute(
                "SELECT platform, COUNT(*) AS cnt FROM seen_matches GROUP BY platform"
            ).fetchall()
            by_status = conn.execute(
                "SELECT link_status, COUNT(*) AS cnt FROM seen_matches GROUP BY link_status"
            ).fetchall()
        stats = {
            "total": int(total),
            "available": 0,
            "used": 0,
            "unknown": 0,
        }
        for p in Platform:
            stats[p.value] = 0
        for row in by_platform:
            stats[row["platform"]] = int(row["cnt"])
        for row in by_status:
            stats[row["link_status"]] = int(row["cnt"])
        return stats

    async def get_stats(self) -> dict[str, int]:
        async with self._lock:
            return await asyncio.to_thread(self._get_stats_sync)

    def _set_state_sync(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO bot_state (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()

    def _get_state_sync(self, key: str, default: str | None = None) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM bot_state WHERE key = ?", (key,)
            ).fetchone()
            return str(row["value"]) if row else default

    async def set_paused(self, paused: bool) -> None:
        async with self._lock:
            await asyncio.to_thread(self._set_state_sync, "paused", "1" if paused else "0")

    async def is_paused(self) -> bool:
        async with self._lock:
            val = await asyncio.to_thread(self._get_state_sync, "paused", "0")
            return val == "1"
