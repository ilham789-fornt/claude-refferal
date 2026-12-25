from __future__ import annotations

import json
import json as json_lib
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

from claude_referral_bot.config import Settings  # noqa: E402
from claude_referral_bot.extractor import (  # noqa: E402
    extract_matches_from_post,
    unmask_obfuscated_text,
)
from claude_referral_bot.gemini_agent import (  # noqa: E402
    GeminiAgent,
    GeminiWebDiscoveryScraper,
)
from claude_referral_bot.models import LinkStatus, Platform, SocialPost  # noqa: E402
from claude_referral_bot.monitor import ReferralMonitor  # noqa: E402
from claude_referral_bot.scrapers import (  # noqa: E402
    BlueskyScraper,
    GitHubScraper,
    HackerNewsScraper,
    MastodonScraper,
)
from claude_referral_bot.storage import ReferralStorage  # noqa: E402


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


class _FakeGeminiClient:
    def __init__(self, responses: list[_FakeResponse]):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    async def post(self, url: str, json: dict) -> _FakeResponse:
        self.calls.append((url, json))
        if self.responses:
            return self.responses.pop(0)
        return _FakeResponse(200, {"candidates": []})


class MultiAgentsTests(unittest.IsolatedAsyncioTestCase):
    def test_unmask_obfuscated_text_extracts_at_zero_cost(self) -> None:
        raw = "Ambil gratis claude[.]ai/referral/Hk7QkPu6rQ dan hxxps://claude (dot) ai / invite / Pass999"
        unmasked = unmask_obfuscated_text(raw)
        self.assertIn("claude.ai/referral/Hk7QkPu6rQ", unmasked)
        self.assertIn("https://claude.ai/invite/Pass999", unmasked)

        post = SocialPost(
            platform=Platform.BLUESKY,
            post_id="1",
            post_url="https://bsky.app/profile/did:plc:abc/post/1",
            author="@user",
            text=raw,
            created_at=datetime.now(timezone.utc),
        )
        matches = extract_matches_from_post(post, strict_url_only=True)
        self.assertEqual(
            {m.referral_url for m in matches},
            {
                "https://claude.ai/referral/Hk7QkPu6rQ",
                "https://claude.ai/invite/Pass999",
            },
        )

    def test_open_web_scrapers_parsers(self) -> None:
        # 1) Bluesky Jetstream event
        bsky_post = BlueskyScraper.parse_jetstream_event(
            {
                "kind": "commit",
                "did": "did:plc:xyz123",
                "commit": {
                    "operation": "create",
                    "collection": "app.bsky.feed.post",
                    "rkey": "3k9abc",
                    "record": {
                        "text": "Free Claude guest pass here",
                        "createdAt": "2026-12-25T12:00:00Z",
                        "embed": {
                            "external": {"uri": "https://claude.ai/referral/BskyCode7"}
                        },
                    },
                },
            }
        )
        self.assertIsNotNone(bsky_post)
        assert bsky_post is not None
        self.assertEqual(bsky_post.platform, Platform.BLUESKY)
        self.assertIn("https://claude.ai/referral/BskyCode7", bsky_post.candidate_urls)

        # Noise post ignored
        self.assertIsNone(
            BlueskyScraper.parse_jetstream_event(
                {
                    "kind": "commit",
                    "did": "did:plc:1",
                    "commit": {
                        "operation": "create",
                        "collection": "app.bsky.feed.post",
                        "rkey": "1",
                        "record": {"text": "Claude Monet painting at museum"},
                    },
                }
            )
        )

        # 2) Hacker News
        hn_posts = HackerNewsScraper.parse_hits(
            {
                "hits": [
                    {
                        "objectID": "445566",
                        "author": "pg",
                        "comment_text": '<p>Pass: <a href="https://claude.ai/referral/HNPass88">link</a></p>',
                        "created_at_i": 1798192800,
                        "_tags": ["comment"],
                    }
                ]
            }
        )
        self.assertEqual(len(hn_posts), 1)
        self.assertEqual(hn_posts[0].platform, Platform.HACKERNEWS)
        self.assertIn("https://claude.ai/referral/HNPass88", hn_posts[0].candidate_urls)

        # 3) Mastodon
        masto_posts = MastodonScraper.parse_statuses(
            [
                {
                    "id": "8899",
                    "url": "https://mastodon.social/@dev/8899",
                    "created_at": "2026-12-25T12:00:00.000Z",
                    "account": {"acct": "dev"},
                    "content": '<p>Share <a href="https://claude.ai/referral/MastoPass1">invite</a></p>',
                }
            ],
            instance="mastodon.social",
        )
        self.assertEqual(len(masto_posts), 1)
        self.assertEqual(masto_posts[0].platform, Platform.MASTODON)
        self.assertIn("https://claude.ai/referral/MastoPass1", masto_posts[0].candidate_urls)

        # 4) GitHub
        gh_posts = GitHubScraper.parse_issues(
            {
                "items": [
                    {
                        "id": 77,
                        "html_url": "https://github.com/org/repo/issues/1",
                        "title": "Claude guest pass",
                        "body": "https://claude.ai/referral/GitHubPass2",
                        "user": {"login": "octo"},
                        "created_at": "2026-12-25T12:00:00Z",
                    }
                ]
            }
        )
        self.assertEqual(len(gh_posts), 1)
        self.assertEqual(gh_posts[0].platform, Platform.GITHUB)

    async def test_bozrouter_ai_extractor_uses_openai_compatible_gateway(self) -> None:
        class _FakeBozResponse:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload
                self.text = json.dumps(payload)

            def json(self) -> dict:
                return self._payload

        class _FakeBozClient:
            def __init__(self):
                self.calls: list[tuple[str, dict, dict]] = []

            async def post(self, url: str, *, headers: dict, json: dict):
                self.calls.append((url, headers, json))
                return _FakeBozResponse(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json_lib.dumps(
                                        {
                                            "referral_urls": [
                                                "https://claude.ai/referral/BozPy77"
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    },
                )

        settings = Settings(
            telegram_bot_token="tok",
            bozrouter_api_key="sk-boz-test",
            bozrouter_base_url="https://api.bozrouter.com/v1",
            bozrouter_model="deepseek-v4.1-flash-1214",
            gemini_ai_extractor=True,
            gemini_max_daily_calls=5,
            referral_strict_url_only=True,
        )
        fake_client = _FakeBozClient()
        agent = GeminiAgent(settings, client=fake_client)  # type: ignore[arg-type]

        ready, desc = agent.extractor_status_summary()
        self.assertTrue(ready)
        self.assertIn("BozRouter/deepseek-v4.1-flash-1214", desc)
        # Discovery stays disabled unless explicitly enabled or Gemini is configured.
        discover_ready, _ = agent.discovery_status_summary()
        self.assertFalse(discover_ready)

        post = SocialPost(
            platform=Platform.X,
            post_id="boz-1",
            post_url="https://x.com/a/status/boz-1",
            author="@a",
            text="Claude referral pass gratis claude[.]ai/referral/BozPy77",
            created_at=datetime.now(timezone.utc),
        )
        matches = await agent.extract_matches_from_post(post, strict_url_only=True)
        self.assertEqual(len(fake_client.calls), 1)
        url, headers, payload = fake_client.calls[0]
        self.assertEqual(url, "https://api.bozrouter.com/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer sk-boz-test")
        self.assertEqual(payload["model"], "deepseek-v4.1-flash-1214")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].referral_url, "https://claude.ai/referral/BozPy77")

    async def test_gemini_ai_extractor_and_discovery_respect_quotas_and_monitor(self) -> None:
        settings = Settings(
            telegram_bot_token="dummy",
            gemini_api_key="test-key",
            gemini_model="gemini-2.5-flash-lite",
            gemini_ai_extractor=True,
            gemini_max_daily_calls=2,
            gemini_web_discovery=True,
            gemini_web_search_interval_seconds=300,
            gemini_max_daily_searches=1,
            referral_strict_url_only=True,
            auto_check_links=False,
            max_post_age_minutes=30,
        )
        fake_client = _FakeGeminiClient(
            [
                _FakeResponse(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "referral_urls": [
                                                        "https://claude.ai/referral/SplitCode77",
                                                        "https://evil.example.com/bad",
                                                    ]
                                                }
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                ),
                _FakeResponse(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                [
                                                    {
                                                        "post_url": "https://blog.example.org/claude-pass",
                                                        "referral_url": "https://claude.ai/referral/WebFound99",
                                                        "author": "blogger",
                                                        "snippet": "Fresh guest pass",
                                                    }
                                                ]
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                ),
            ]
        )
        agent = GeminiAgent(settings, client=fake_client)

        # Non-promising post skips Gemini completely
        noise_post = SocialPost(
            platform=Platform.X,
            post_id="0",
            post_url="https://x.com/a/status/0",
            author="@a",
            text="Having coffee this morning",
            created_at=datetime.now(timezone.utc),
        )
        self.assertEqual(
            await agent.extract_matches_from_post(noise_post, strict_url_only=True),
            [],
        )
        self.assertEqual(len(fake_client.calls), 0)

        # Promising split post uses Gemini Flash-Lite + validates strict URL
        split_post = SocialPost(
            platform=Platform.X,
            post_id="1",
            post_url="https://x.com/a/status/1",
            author="@a",
            text="Claude referral pass 7 hari: gabungkan alamat claude dan kode SplitCode77",
            created_at=datetime.now(timezone.utc),
        )
        ai_matches = await agent.extract_matches_from_post(split_post, strict_url_only=True)
        self.assertEqual(len(ai_matches), 1)
        self.assertEqual(ai_matches[0].referral_url, "https://claude.ai/referral/SplitCode77")
        self.assertIn("gemini-2.5-flash-lite", fake_client.calls[0][0])

        # Web discovery calls Gemini google_search once, then throttles/caps
        web_scraper = GeminiWebDiscoveryScraper(agent)
        web_posts = await web_scraper.fetch_recent_posts()
        self.assertEqual(len(web_posts), 1)
        self.assertEqual(web_posts[0].platform, Platform.WEB)
        self.assertEqual(await web_scraper.fetch_recent_posts(), [])

        # Monitor uses GeminiWebDiscoveryScraper + notifies match
        with tempfile.TemporaryDirectory() as tmp:
            storage = ReferralStorage(Path(tmp) / "test.db")
            await storage.init()
            notified = []

            class _PreloadedWebScraper:
                platform = Platform.WEB

                def status_summary(self):
                    return True, "Mock Web"

                async def fetch_recent_posts(self):
                    return web_posts

                async def close(self):
                    return None

            monitor = ReferralMonitor(
                settings=settings,
                storage=storage,
                scrapers=[_PreloadedWebScraper()],
                gemini_agent=agent,
                on_match=lambda m: _append_async(notified, m),
            )
            matches, _ = await monitor.scan_once()
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].referral_url, "https://claude.ai/referral/WebFound99")
            self.assertEqual(len(notified), 1)
            stats = await storage.get_stats()
            self.assertEqual(stats["web"], 1)


async def _append_async(target: list, item) -> None:
    target.append(item)


if __name__ == "__main__":
    unittest.main()
