from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from claude_referral_bot.config import Settings
from claude_referral_bot.models import Platform, SocialPost
from claude_referral_bot.scrapers.session_pool import (
    SessionPool,
    mask_proxy,
    parse_proxy_config,
)
from claude_referral_bot.scrapers.threads import ThreadsScraper
from claude_referral_bot.scrapers.x_twitter import XTwitterScraper


class SessionPoolUnitTests(unittest.TestCase):
    def test_proxy_config_parsing_and_masking(self) -> None:
        cfg = parse_proxy_config("http://user-zz:p%40ss-zz@proxy.example.com:3128")
        self.assertEqual(
            cfg,
            {
                "server": "http://proxy.example.com:3128",
                "username": "user-zz",
                "password": "p@ss-zz",
            },
        )
        masked = mask_proxy("http://user-zz:p%40ss-zz@proxy.example.com:3128")
        self.assertEqual(masked, "http://proxy.example.com:3128")
        self.assertNotIn("user-zz", masked)
        self.assertNotIn("p@ss-zz", masked)
        self.assertIsNone(parse_proxy_config(""))
        self.assertEqual(mask_proxy(""), "direct")
        self.assertEqual(
            parse_proxy_config("socks5://u:p@127.0.0.1:1080"),
            {"server": "socks5://127.0.0.1:1080", "username": "u", "password": "p"},
        )

    def test_pool_round_robin_proxy_pinning_and_cooldown(self) -> None:
        sessions = [
            {"label": "a", "auth_token": "ta"},
            {"label": "b", "auth_token": "tb"},
            {"label": "c", "auth_token": "tc", "proxy": "socks5://explicit:pw@9.9.9.9:1080"},
        ]
        proxies = [
            "http://u1:secret1@1.1.1.1:8000",
            "http://u2:secret2@2.2.2.2:8000",
        ]
        pool = SessionPool(sessions, proxies, cooldown_seconds=60)

        self.assertEqual(len(pool), 3)
        self.assertEqual(pool.slots[0].proxy, proxies[0])
        self.assertEqual(pool.slots[1].proxy, proxies[1])
        self.assertEqual(pool.slots[2].proxy, "socks5://explicit:pw@9.9.9.9:1080")
        self.assertEqual(pool.slots[0].proxy_config["server"], "http://1.1.1.1:8000")

        self.assertEqual(pool.acquire().label, "a")
        self.assertEqual(pool.acquire().label, "b")
        self.assertEqual(pool.acquire().label, "c")

        with self.assertLogs(
            "claude_referral_bot.scrapers.session_pool", level="WARNING"
        ) as captured:
            pool.mark_failure(pool.slots[0], "HTTP 429", cooldown_seconds=30)
            self.assertFalse(pool.record_empty(pool.slots[1], "0 post", threshold=2))
            self.assertTrue(pool.record_empty(pool.slots[1], "0 post", threshold=2))

        log_text = "\n".join(captured.output)
        self.assertNotIn("secret1", log_text)
        self.assertNotIn("secret2", log_text)
        self.assertNotIn("explicit:pw", log_text)
        self.assertIn("1.1.1.1:8000", log_text)
        self.assertIn("2.2.2.2:8000", log_text)

        # Slot a and b are cooling; c remains available and is rotated to.
        self.assertEqual(pool.acquire().label, "c")
        self.assertFalse(pool.all_cooling())
        pool.mark_failure(pool.slots[2], "rate limit", cooldown_seconds=30)
        self.assertTrue(pool.all_cooling())
        self.assertIsNone(pool.acquire())

    def test_record_empty_only_cools_after_threshold_and_backoff_caps(self) -> None:
        pool = SessionPool([{"label": "only"}], [], cooldown_seconds=100)
        slot = pool.slots[0]
        self.assertFalse(pool.record_empty(slot, "0 post", threshold=2))
        self.assertFalse(pool.all_cooling())
        self.assertTrue(pool.record_empty(slot, "0 post", threshold=2))
        self.assertTrue(pool.all_cooling())
        self.assertGreater(slot.cooldown_until, 0)

        # Exponential backoff for repeated explicit failures is capped at 1800s.
        import time

        slot.cooldown_until = 0.0
        slot.failures = 0
        pool.mark_failure(slot, "fail")
        self.assertGreater(slot.cooldown_until - time.monotonic(), 0)
        self.assertLessEqual(
            slot.cooldown_until - time.monotonic(), slot.max_cooldown_seconds
        )
        for _ in range(5):
            slot.cooldown_until = 0.0
            pool.mark_failure(slot, "fail")
        remaining = slot.cooldown_until - time.monotonic()
        self.assertGreater(remaining, 0)
        self.assertLessEqual(remaining, slot.max_cooldown_seconds)


class SessionPoolConfigTests(unittest.TestCase):
    def test_env_parsing_session_and_proxy_pools(self) -> None:
        x_sessions = {
            "sessions": [
                {
                    "label": "x-a",
                    "auth_token": "tok-a",
                    "ct0": "ct0-a",
                    "proxy": "http://u:p@10.0.0.1:8080",
                }
            ]
        }
        th_sessions = [
            {
                "label": "th-a",
                "sessionid": "sess-a",
                "csrftoken": "csrf-a",
                "ds_user_id": "42",
            }
        ]
        env = {
            "X_SESSION_POOL": json.dumps(x_sessions),
            "X_PROXY_POOL": "http://u2:p2@10.0.0.2:8080\nhttp://u3:p3@10.0.0.3:8080",
            "THREADS_SESSION_POOL": json.dumps(th_sessions),
            "THREADS_PROXY_POOL": json.dumps(["http://u4:p4@10.0.0.4:9000"]),
            "SESSION_COOLDOWN_SECONDS": "120",
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=False):
            settings = Settings.from_env(env_file=Path(tmp) / "missing.env")
        self.assertEqual(settings.x_sessions, x_sessions["sessions"])
        self.assertEqual(settings.x_proxies, env["X_PROXY_POOL"].splitlines())
        self.assertEqual(settings.threads_sessions, th_sessions)
        self.assertEqual(settings.threads_proxies, ["http://u4:p4@10.0.0.4:9000"])
        self.assertEqual(settings.session_cooldown_seconds, 120)

    def test_malformed_session_pool_does_not_crash(self) -> None:
        env = {
            "X_SESSION_POOL": "{not json",
            "THREADS_SESSION_POOL": json.dumps({"wrong_key": [{"sessionid": "x"}]}),
            "X_PROXY_POOL": "[broken",
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=False):
            settings = Settings.from_env(env_file=Path(tmp) / "missing.env")
        self.assertEqual(settings.x_sessions, [])
        self.assertEqual(settings.threads_sessions, [])
        self.assertEqual(settings.x_proxies, [])

    def test_legacy_single_session_settings_still_build_one_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            settings = Settings(
                telegram_bot_token="tok",
                x_auth_token="legacy-x-token",
                x_ct0="legacy-x-ct0",
                x_storage_state_path=missing,
                threads_sessionid="legacy-th-session",
                threads_csrftoken="legacy-th-csrf",
                threads_storage_state_path=missing,
            )
            x = XTwitterScraper(settings)
            t = ThreadsScraper(settings)
            self.assertFalse(settings.x_sessions)
            self.assertFalse(settings.threads_sessions)
            self.assertEqual(len(x._sessions), 1)
            self.assertEqual(x._sessions.slots[0].data["auth_token"], "legacy-x-token")
            self.assertEqual(x._sessions.slots[0].proxy, None)
            self.assertTrue(x._pool_ready())
            self.assertEqual(len(t._sessions), 1)
            self.assertEqual(t._sessions.slots[0].data["sessionid"], "legacy-th-session")
            self.assertTrue(t._pool_ready())
            x_ready, x_info = x.status_summary()
            t_ready, t_info = t.status_summary()
            self.assertTrue(x_ready)
            self.assertIn("X_AUTH_TOKEN", x_info)
            self.assertTrue(t_ready)
            self.assertIn("THREADS_SESSIONID", t_info)


class SessionPoolRotationAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_x_rotates_to_next_session_after_rate_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "x.json"
            settings = Settings(
                telegram_bot_token="tok",
                x_sessions=[
                    {"label": "x-1", "auth_token": "t1"},
                    {"label": "x-2", "auth_token": "t2"},
                ],
                x_storage_state_path=missing,
                fast_mode=True,
                x_scan_home=False,
                x_watch_profiles=[],
                playwright_headless=False,
                web_search_fallback=False,
                session_cooldown_seconds=60,
            )
            scraper = XTwitterScraper(settings)
            calls: list[str] = []

            async def fake_ctx(slot=None):
                return object()

            async def fake_live(context, search_url, label, raw_query, slot):
                calls.append(slot.label)
                if slot.index == 0:
                    raise RuntimeError("429 rate limit")
                return [
                    SocialPost(
                        platform=Platform.X,
                        post_id="tweet-1",
                        post_url="https://x.com/a/status/tweet-1",
                        author="@a",
                        text="https://claude.ai/referral/POOLX1",
                        source_context=label,
                    )
                ]

            scraper._ensure_playwright_context = fake_ctx  # type: ignore[method-assign]
            scraper._scrape_x_live_tab = fake_live  # type: ignore[method-assign]

            posts = await scraper._fetch_via_playwright()
            self.assertEqual([p.post_id for p in posts], ["tweet-1"])
            self.assertEqual(calls, ["x-1", "x-2"])
            self.assertGreater(scraper._sessions.slots[0].cooldown_until, 0)
            self.assertEqual(scraper._sessions.slots[1].failures, 0)

            # Second tick skips the cooling slot and reuses the healthy slot.
            calls.clear()
            posts = await scraper._fetch_via_playwright()
            self.assertEqual([p.post_id for p in posts], ["tweet-1"])
            self.assertEqual(calls, ["x-2"])

            # When all sessions are cooling, scan is skipped without acquiring browsers.
            scraper._sessions.mark_failure(
                scraper._sessions.slots[1], "429", cooldown_seconds=60
            )

            async def must_not_launch(*args, **kwargs):
                raise AssertionError("browser should not launch while all cooling")

            scraper._ensure_playwright_context = must_not_launch  # type: ignore[method-assign]
            posts = await scraper._fetch_via_playwright()
            self.assertEqual(posts, [])
            await scraper.close()

    async def test_threads_rotates_to_next_session_after_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "threads.json"
            settings = Settings(
                telegram_bot_token="tok",
                threads_sessions=[
                    {"label": "th-1", "sessionid": "s1"},
                    {"label": "th-2", "sessionid": "s2"},
                ],
                threads_storage_state_path=missing,
                fast_mode=True,
                threads_scan_home=False,
                threads_watch_profiles=[],
                playwright_headless=False,
                web_search_fallback=False,
                search_queries=["claude.ai/referral"],
                session_cooldown_seconds=60,
            )
            scraper = ThreadsScraper(settings)
            calls: list[str] = []

            async def fake_ctx(slot):
                return object()

            async def fake_live(context, query, slot):
                calls.append(slot.label)
                if slot.index == 0:
                    raise RuntimeError("Threads 429 rate limit")
                return [
                    SocialPost(
                        platform=Platform.THREADS,
                        post_id="post-1",
                        post_url="https://www.threads.com/@a/post/post-1",
                        author="@a",
                        text="https://claude.ai/referral/POOLTH1",
                        source_context=f"fast:{query}",
                    )
                ]

            scraper._ensure_playwright_context = fake_ctx  # type: ignore[method-assign]
            scraper._scrape_threads_live_tab = fake_live  # type: ignore[method-assign]

            posts = await scraper._fetch_via_playwright()
            self.assertEqual([p.post_id for p in posts], ["post-1"])
            self.assertEqual(calls, ["th-1", "th-2"])
            self.assertGreater(scraper._sessions.slots[0].cooldown_until, 0)
            self.assertEqual(scraper._sessions.slots[1].failures, 0)

            scraper._sessions.mark_failure(
                scraper._sessions.slots[1], "429", cooldown_seconds=60
            )
            posts = await scraper._fetch_via_playwright()
            self.assertEqual(posts, [])
            await scraper.close()


if __name__ == "__main__":
    unittest.main()
