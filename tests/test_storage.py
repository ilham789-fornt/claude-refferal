import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from claude_referral_bot.models import LinkStatus, Platform, ReferralMatch, SocialPost
from claude_referral_bot.storage import ReferralStorage


class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        self.storage = ReferralStorage(self.db_path)
        await self.storage.init()

    async def asyncTearDown(self) -> None:
        self.tmpdir.cleanup()

    async def test_deduplication_status_filtering_and_stats(self) -> None:
        now = datetime.now(timezone.utc)
        m1 = ReferralMatch(
            platform=Platform.REDDIT,
            post_id="1",
            post_url="https://reddit.com/r/ClaudeAI/1",
            referral_url="https://claude.ai/referral/CODE1",
            author="u/a",
            snippet="ref 1",
            link_status=LinkStatus.AVAILABLE,
            status_reason="Aktif",
            last_checked_at=now - timedelta(minutes=10),
        )
        m1_repost_on_x = ReferralMatch(
            platform=Platform.X,
            post_id="2",
            post_url="https://x.com/a/status/2",
            referral_url="https://claude.ai/referral/CODE1",
            author="@a",
            snippet="ref 1 on x",
        )
        m2 = ReferralMatch(
            platform=Platform.THREADS,
            post_id="3",
            post_url="https://threads.com/@b/post/3",
            referral_url="https://claude.ai/invite/CODE2",
            author="@b",
            snippet="ref 2",
            link_status=LinkStatus.USED,
            status_reason="Sudah dipakai",
            last_checked_at=now,
        )

        self.assertTrue(await self.storage.record_if_new(m1, dedup_by_referral_url=True))
        self.assertIsNotNone(m1.id)
        self.assertFalse(await self.storage.record_if_new(m1, dedup_by_referral_url=True))
        self.assertFalse(
            await self.storage.record_if_new(m1_repost_on_x, dedup_by_referral_url=True)
        )
        self.assertTrue(await self.storage.record_if_new(m2, dedup_by_referral_url=True))

        stats = await self.storage.get_stats()
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["available"], 1)
        self.assertEqual(stats["used"], 1)

        avail_list = await self.storage.list_matches_by_status(LinkStatus.AVAILABLE)
        self.assertEqual(len(avail_list), 1)
        self.assertEqual(avail_list[0].referral_url, "https://claude.ai/referral/CODE1")

        used_list = await self.storage.list_matches_by_status(LinkStatus.USED)
        self.assertEqual(len(used_list), 1)
        self.assertEqual(used_list[0].referral_url, "https://claude.ai/invite/CODE2")

        stale = await self.storage.list_links_for_recheck(limit=10, stale_seconds=300)
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0].id, m1.id)

        updated = await self.storage.update_link_status(
            m1.id, LinkStatus.USED, "Sekarang sudah diklaim"
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated.link_status, LinkStatus.USED)
        self.assertEqual((await self.storage.get_stats())["used"], 2)

    async def test_migrates_legacy_database_without_status_columns(self) -> None:
        legacy_path = Path(self.tmpdir.name) / "legacy.db"
        with sqlite3.connect(legacy_path) as conn:
            conn.executescript(
                """
                CREATE TABLE seen_matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    referral_url TEXT NOT NULL,
                    author TEXT NOT NULL,
                    snippet TEXT NOT NULL,
                    source_context TEXT NOT NULL DEFAULT '',
                    found_at TEXT NOT NULL
                );
                INSERT INTO seen_matches (platform, post_id, post_url, referral_url, author, snippet, source_context, found_at)
                VALUES ('reddit', 'legacy1', 'https://reddit.com/r/1', 'https://claude.ai/referral/OLD', 'u/old', 'old', '', '2026-01-01T00:00:00+00:00');
                """
            )
        legacy_storage = ReferralStorage(legacy_path)
        await legacy_storage.init()
        items = await legacy_storage.list_matches_by_status()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].link_status, LinkStatus.UNKNOWN)

    async def test_subscribers_and_pause_state(self) -> None:
        await self.storage.add_subscriber(111222)
        await self.storage.add_subscriber(111222)
        self.assertEqual(await self.storage.list_subscribers(), [111222])

        self.assertFalse(await self.storage.is_paused())
        await self.storage.set_paused(True)
        self.assertTrue(await self.storage.is_paused())

    async def test_seen_posts_skips_previously_checked_invalid_posts(self) -> None:
        p1 = SocialPost(
            platform=Platform.X,
            post_id="10",
            post_url="https://x.com/u/status/10",
            author="@u",
            text="No valid referral link",
        )
        p2 = SocialPost(
            platform=Platform.X,
            post_id="11",
            post_url="https://x.com/u/status/11",
            author="@u",
            text="https://claude.ai/referral/VALID11",
        )
        await self.storage.mark_posts_seen([(Platform.X, p1.post_url, "no_valid_referral")])
        unseen = await self.storage.filter_unseen_posts([p1, p2])
        self.assertEqual([p.post_id for p in unseen], ["11"])


if __name__ == "__main__":
    unittest.main()
