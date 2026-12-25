import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from claude_referral_bot.config import Settings
from claude_referral_bot.formatter import (
    BOT_MENU_COMMANDS,
    build_keyboard_spec,
    build_menu_aiogram_keyboard,
    build_menu_keyboard_spec,
    build_reply_menu_keyboard,
    format_links_list_pages,
    format_match_html,
    format_menu_html,
)
from claude_referral_bot.link_checker import LinkCheckResult
from claude_referral_bot.models import LinkStatus, Platform, ReferralMatch, SocialPost
from claude_referral_bot.monitor import ReferralMonitor
from claude_referral_bot.scrapers.base import BaseScraper
from claude_referral_bot.scrapers.reddit import RedditScraper
from claude_referral_bot.scrapers.x_twitter import XTwitterScraper
from claude_referral_bot.storage import ReferralStorage


class _FakeScraper(BaseScraper):
    def __init__(
        self, platform: Platform, posts: list[SocialPost] | None = None, fail: bool = False
    ) -> None:
        self.platform = platform
        self._posts = posts or []
        self._fail = fail

    def status_summary(self) -> tuple[bool, str]:
        return True, "Fake ready"

    async def fetch_recent_posts(self) -> list[SocialPost]:
        if self._fail:
            raise RuntimeError("Network timeout")
        return list(self._posts)


class _FakeLinkChecker:
    def __init__(self, statuses: dict[str, LinkStatus]) -> None:
        self.statuses = statuses

    async def check_url(self, url: str) -> LinkCheckResult:
        st = self.statuses.get(url, LinkStatus.UNKNOWN)
        return LinkCheckResult(
            url=url,
            status=st,
            reason=f"Mock status {st.value}",
            checked_at=datetime.now(timezone.utc),
        )

    async def close(self) -> None:
        return None


class MonitorAndFormatterTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_once_auto_checks_links_and_tracks_recheck_transitions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = Settings(
                telegram_bot_token="dummy",
                db_path=Path(tmpdir) / "monitor.db",
                max_initial_notifications=5,
                auto_check_links=True,
                notify_used_links=False,
            )
            storage = ReferralStorage(settings.db_path)
            await storage.init()

            posts = [
                SocialPost(
                    platform=Platform.REDDIT,
                    post_id="p1",
                    post_url="https://www.reddit.com/r/ClaudeAI/comments/p1/",
                    author="u/user1",
                    text="Active link https://claude.ai/referral/ACTIVE1",
                ),
                SocialPost(
                    platform=Platform.REDDIT,
                    post_id="p2",
                    post_url="https://www.reddit.com/r/ClaudeAI/comments/p2/",
                    author="u/user2",
                    text="Already claimed https://claude.ai/referral/USED1",
                ),
            ]

            checker = _FakeLinkChecker(
                {
                    "https://claude.ai/referral/ACTIVE1": LinkStatus.AVAILABLE,
                    "https://claude.ai/referral/USED1": LinkStatus.USED,
                }
            )
            notified: list[ReferralMatch] = []
            changes_notified: list[tuple[int | None, LinkStatus, LinkStatus]] = []

            async def on_match(match: ReferralMatch) -> None:
                notified.append(match)

            async def on_status_change(
                match: ReferralMatch, old_st: LinkStatus, new_st: LinkStatus
            ) -> None:
                changes_notified.append((match.id, old_st, new_st))

            monitor = ReferralMonitor(
                settings=settings,
                storage=storage,
                scrapers=[
                    _FakeScraper(Platform.REDDIT, posts=posts),
                    _FakeScraper(Platform.X, fail=True),
                ],
                on_match=on_match,
                link_checker=checker,  # type: ignore[arg-type]
                on_status_change=on_status_change,
            )

            matches, results = await monitor.scan_once()
            self.assertEqual(len(matches), 2)
            # notify_used_links=False suppresses notification for USED1, while still storing it
            self.assertEqual(len(notified), 1)
            self.assertEqual(notified[0].referral_url, "https://claude.ai/referral/ACTIVE1")
            self.assertEqual(notified[0].link_status, LinkStatus.AVAILABLE)

            x_res = next(r for r in results if r.platform == Platform.X)
            self.assertIn("Network timeout", x_res.error or "")

            # Simulate ACTIVE1 getting claimed later, then recheck
            checker.statuses["https://claude.ai/referral/ACTIVE1"] = LinkStatus.USED
            # Make last_checked_at appear stale
            await storage.update_link_status(
                notified[0].id,  # type: ignore[arg-type]
                LinkStatus.AVAILABLE,
                "Old",
                checked_at=datetime.now(timezone.utc) - timedelta(minutes=10),
            )
            transitions = await monitor.recheck_links(limit=10, stale_seconds=60)
            self.assertEqual(len(transitions), 1)
            self.assertEqual(transitions[0][1], LinkStatus.AVAILABLE)
            self.assertEqual(transitions[0][2], LinkStatus.USED)
            self.assertEqual(len(changes_notified), 1)

    async def test_streaming_dispatch_notifies_fast_platform_before_slow_platform(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = Settings(
                telegram_bot_token="dummy",
                db_path=Path(tmpdir) / "fast.db",
                auto_check_links=True,
                link_check_timeout_seconds=1,
            )
            storage = ReferralStorage(settings.db_path)
            await storage.init()

            events: list[str] = []

            class _FastThreads(_FakeScraper):
                async def fetch_recent_posts(self) -> list[SocialPost]:
                    events.append("threads_done")
                    return list(self._posts)

            class _SlowReddit(_FakeScraper):
                async def fetch_recent_posts(self) -> list[SocialPost]:
                    await asyncio.sleep(0.15)
                    events.append("reddit_done")
                    return []

            fast_post = SocialPost(
                platform=Platform.THREADS,
                post_id="t1",
                post_url="https://www.threads.com/@a/post/t1",
                author="@a",
                text="https://claude.ai/referral/FAST1234",
            )

            async def on_match(match: ReferralMatch) -> None:
                events.append(f"notified:{match.referral_url}")

            monitor = ReferralMonitor(
                settings=settings,
                storage=storage,
                scrapers=[
                    _SlowReddit(Platform.REDDIT),
                    _FastThreads(Platform.THREADS, posts=[fast_post]),
                ],
                on_match=on_match,
                link_checker=_FakeLinkChecker(
                    {"https://claude.ai/referral/FAST1234": LinkStatus.AVAILABLE}
                ),  # type: ignore[arg-type]
            )
            await monitor.scan_once()
            self.assertEqual(
                events,
                [
                    "threads_done",
                    "notified:https://claude.ai/referral/FAST1234",
                    "reddit_done",
                ],
            )

    async def test_invalid_and_used_posts_are_never_rechecked(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = Settings(
                telegram_bot_token="dummy",
                db_path=Path(tmpdir) / "skip.db",
                auto_check_links=True,
                notify_used_links=False,
            )
            storage = ReferralStorage(settings.db_path)
            await storage.init()

            checked_urls: list[str] = []

            class _CountingChecker(_FakeLinkChecker):
                async def check_url(self, url: str) -> LinkCheckResult:
                    checked_urls.append(url)
                    return await super().check_url(url)

            posts = [
                SocialPost(
                    platform=Platform.X,
                    post_id="bad_post",
                    post_url="https://x.com/u/status/bad_post",
                    author="@u",
                    text="Cuma ngobrol soal claude.ai/login bukan referral",
                ),
                SocialPost(
                    platform=Platform.X,
                    post_id="used_post",
                    post_url="https://x.com/u/status/used_post",
                    author="@u",
                    text="https://claude.ai/referral/DEAD9999",
                ),
            ]

            monitor = ReferralMonitor(
                settings=settings,
                storage=storage,
                scrapers=[_FakeScraper(Platform.X, posts=posts)],
                on_match=lambda m: asyncio.sleep(0),
                link_checker=_CountingChecker(
                    {"https://claude.ai/referral/DEAD9999": LinkStatus.USED}
                ),  # type: ignore[arg-type]
            )

            # Tick 1 checks DEAD9999 once and records both bad_post & used_post in seen_posts
            await monitor.scan_once()
            self.assertEqual(checked_urls, ["https://claude.ai/referral/DEAD9999"])

            # Tick 2 receives the exact same posts; neither should trigger check_url again
            await monitor.scan_once()
            self.assertEqual(checked_urls, ["https://claude.ai/referral/DEAD9999"])

            # Background recheck must also ignore USED links
            await monitor.recheck_links(limit=10, stale_seconds=0)
            self.assertEqual(checked_urls, ["https://claude.ai/referral/DEAD9999"])

    def test_formatter_shows_status_list_pages_and_action_buttons(self) -> None:
        m_avail = ReferralMatch(
            id=1,
            platform=Platform.X,
            post_id="99",
            post_url="https://x.com/alice/status/99",
            referral_url="https://claude.ai/referral/ALICE99",
            author="@alice",
            snippet="Grab my Claude referral pass!",
            link_status=LinkStatus.AVAILABLE,
            status_reason="Halaman undangan aktif",
        )
        m_used = ReferralMatch(
            id=2,
            platform=Platform.REDDIT,
            post_id="100",
            post_url="https://reddit.com/r/ClaudeAI/100",
            referral_url="https://claude.ai/referral/USED100",
            author="u/bob",
            snippet="Old link",
            link_status=LinkStatus.USED,
            status_reason="Already redeemed",
        )

        msg = format_match_html(m_avail)
        self.assertIn("https://x.com/alice/status/99", msg)
        self.assertIn("<code>https://claude.ai/referral/ALICE99</code>", msg)
        self.assertIn("Belum Dipakai (Aktif)", msg)

        kb = build_keyboard_spec(m_avail)
        self.assertEqual(kb[0][0]["copy_text"], "https://claude.ai/referral/ALICE99")
        self.assertEqual(kb[1][0]["url"], "https://x.com/alice/status/99")
        self.assertEqual(kb[2][0]["callback_data"], "recheck:1")
        self.assertEqual(kb[2][1]["callback_data"], "mark_used:1")

        kb_used = build_keyboard_spec(m_used)
        self.assertEqual(kb_used[2][1]["callback_data"], "mark_avail:2")

        pages = format_links_list_pages(
            [m_avail, m_used],
            {"available": 1, "used": 1, "unknown": 0},
        )
        self.assertEqual(len(pages), 1)
        self.assertIn("BELUM DIPAKAI (AKTIF)", pages[0])
        self.assertIn("SUDAH DIPAKAI / EXPIRED", pages[0])
        self.assertIn("ALICE99", pages[0])
        self.assertIn("USED100", pages[0])

    def test_reddit_and_x_payload_parsers(self) -> None:
        reddit_payload = {
            "data": {
                "children": [
                    {
                        "data": {
                            "id": "r1",
                            "permalink": "/r/ClaudeAI/comments/r1/free_pass/",
                            "title": "Claude invite",
                            "selftext": "https://claude.ai/invite/REDDIT1",
                            "subreddit": "ClaudeAI",
                            "author": "bob",
                            "created_utc": 1700000000,
                        }
                    }
                ]
            }
        }
        r_posts = RedditScraper.parse_listing_payload(reddit_payload)
        self.assertEqual(len(r_posts), 1)
        self.assertEqual(r_posts[0].author, "u/bob")
        self.assertEqual(r_posts[0].source_context, "r/ClaudeAI")

        x_graphql = {
            "data": {
                "search_by_raw_query": {
                    "entries": [
                        {
                            "__typename": "Tweet",
                            "legacy": {
                                "id_str": "888",
                                "full_text": "Here https://t.co/abc",
                                "entities": {
                                    "urls": [
                                        {"expanded_url": "https://claude.ai/referral/X888"}
                                    ]
                                },
                            },
                            "core": {
                                "user_results": {
                                    "result": {"legacy": {"screen_name": "carol"}}
                                }
                            },
                        }
                    ]
                }
            }
        }
        x_posts = XTwitterScraper._extract_from_graphql(x_graphql)
        self.assertEqual(len(x_posts), 1)
        self.assertEqual(x_posts[0].post_url, "https://x.com/carol/status/888")
        self.assertEqual(x_posts[0].candidate_urls, ["https://claude.ai/referral/X888"])

    def test_menu_commands_and_reply_keyboard_builders(self) -> None:
        cmds = [c for c, _ in BOT_MENU_COMMANDS]
        for expected in ("menu", "list", "scan", "check", "status", "recent", "pause", "resume", "start"):
            self.assertIn(expected, cmds)

        menu_txt = format_menu_html(False, 6, {"available": 2, "used": 1, "unknown": 0})
        self.assertIn("Menu Semua Fitur Bot", menu_txt)
        self.assertIn("tiap 6 detik", menu_txt)

        spec_running = build_menu_keyboard_spec(paused=False)
        self.assertEqual(spec_running[-1][0]["callback_data"], "menu_act:toggle_pause")
        self.assertIn("Jeda", spec_running[-1][0]["text"])

        spec_paused = build_menu_keyboard_spec(paused=True)
        self.assertIn("Lanjutkan", spec_paused[-1][0]["text"])

        aiogram_menu = build_menu_aiogram_keyboard(paused=False)
        self.assertGreaterEqual(len(aiogram_menu.inline_keyboard), 4)

        reply_kb = build_reply_menu_keyboard()
        flat_texts = [btn.text for row in reply_kb.keyboard for btn in row]
        self.assertIn("☰ Semua Fitur", flat_texts)
        self.assertIn("📋 Daftar Link", flat_texts)

    async def test_telegram_send_status_renders_all_platforms_and_gemini(self) -> None:
        from claude_referral_bot.gemini_agent import GeminiAgent
        from claude_referral_bot.telegram_bot import TelegramApp

        with tempfile.TemporaryDirectory() as tmpdir:
            settings = Settings(
                telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
                db_path=Path(tmpdir) / "status.db",
            )
            storage = ReferralStorage(settings.db_path)
            await storage.init()
            agent = GeminiAgent(settings)
            scrapers = [_FakeScraper(Platform.X)]
            app = TelegramApp(settings=settings, storage=storage, scrapers=scrapers)
            monitor = ReferralMonitor(
                settings=settings,
                storage=storage,
                scrapers=scrapers,
                gemini_agent=agent,
                on_match=lambda m: asyncio.sleep(0),
            )
            app.attach_monitor(monitor)

            sent_texts: list[str] = []

            class _DummyMsg:
                async def answer(self, text: str, **kwargs) -> None:
                    sent_texts.append(text)

            await app._send_status(_DummyMsg())  # type: ignore[arg-type]
            self.assertEqual(len(sent_texts), 1)
            self.assertIn("Gemini AI Extractor", sent_texts[0])
            self.assertIn("Bluesky:", sent_texts[0])


if __name__ == "__main__":
    unittest.main()
