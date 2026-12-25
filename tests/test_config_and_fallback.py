import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from claude_referral_bot.config import Settings, derive_referral_config
from claude_referral_bot.models import Platform
from claude_referral_bot.scrapers.base import extract_redirect_from_html
from claude_referral_bot.scrapers.reddit import RedditScraper
from claude_referral_bot.scrapers.threads import ThreadsScraper
from claude_referral_bot.scrapers.web_fallback import (
    _unwrap_bing_url,
    parse_bing_rss_xml,
    parse_duckduckgo_html,
)
from claude_referral_bot.scrapers.x_twitter import XTwitterScraper


class ConfigAndFallbackTests(unittest.TestCase):
    def test_derive_referral_config_from_sample_url_and_custom_domain(self) -> None:
        queries, regexes = derive_referral_config("https://claude.ai/referral/MYCODE123")
        self.assertEqual(queries, ["claude.ai/referral"])
        self.assertEqual(len(regexes), 1)
        self.assertRegex("https://claude.ai/referral/OTHER999", regexes[0])

        q2, r2 = derive_referral_config(
            "https://claude.ai/promo/XYZ, https://anthropic.com/invite/ABC"
        )
        self.assertEqual(q2, ["claude.ai/promo", "anthropic.com/invite"])
        self.assertEqual(len(r2), 2)

    def test_cookie_and_fallback_status_summaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_state = Path(tmp) / "missing.json"

            s_cookie = Settings(
                telegram_bot_token="tok",
                x_auth_token="cookie_val",
                x_storage_state_path=missing_state,
                threads_sessionid="th_val",
                threads_storage_state_path=missing_state,
            )
            x_ready, x_info = XTwitterScraper(s_cookie).status_summary()
            t_ready, t_info = ThreadsScraper(s_cookie).status_summary()
            self.assertTrue(x_ready)
            self.assertIn("X_AUTH_TOKEN", x_info)
            self.assertTrue(t_ready)
            self.assertIn("THREADS_SESSIONID", t_info)

            s_fallback = Settings(
                telegram_bot_token="tok",
                x_storage_state_path=missing_state,
                threads_storage_state_path=missing_state,
                web_search_fallback=True,
            )
            xf_ready, xf_info = XTwitterScraper(s_fallback).status_summary()
            tf_ready, tf_info = ThreadsScraper(s_fallback).status_summary()
            self.assertTrue(xf_ready)
            self.assertIn("Fallback", xf_info)
            self.assertTrue(tf_ready)
            self.assertIn("Fallback", tf_info)

            s_creds = Settings(
                telegram_bot_token="tok",
                x_username="user_x",
                x_password="pw_x",
                x_storage_state_path=missing_state,
                threads_username="user_th",
                threads_password="pw_th",
                threads_storage_state_path=missing_state,
            )
            xc_ready, xc_info = XTwitterScraper(s_creds).status_summary()
            tc_ready, tc_info = ThreadsScraper(s_creds).status_summary()
            self.assertTrue(xc_ready)
            self.assertIn("X_USERNAME", xc_info)
            self.assertTrue(tc_ready)
            self.assertIn("THREADS_USERNAME", tc_info)

    def test_parse_duckduckgo_html_for_x_and_threads(self) -> None:
        ddg_html = """
        <div class="results">
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fx.com%2Falice%2Fstatus%2F12345">
              Alice on X
            </a>
            <a class="result__snippet">
              Sharing my pass https://claude.ai/referral/DDG111
            </a>
          </div>
          <div class="result">
            <a class="result__a" href="https://www.threads.com/@bob/post/C999abc">
              Bob on Threads
            </a>
            <a class="result__snippet">
              Free Claude invite https://claude.ai/invite/TH999
            </a>
          </div>
        </div>
        """
        x_posts = parse_duckduckgo_html(ddg_html, Platform.X)
        self.assertEqual(len(x_posts), 1)
        self.assertEqual(x_posts[0].post_url, "https://x.com/alice/status/12345")
        self.assertEqual(x_posts[0].author, "@alice")
        self.assertIn("https://claude.ai/referral/DDG111", x_posts[0].text)

        t_posts = parse_duckduckgo_html(ddg_html, Platform.THREADS)
        self.assertEqual(len(t_posts), 1)
        self.assertEqual(t_posts[0].post_url, "https://www.threads.com/@bob/post/C999abc")
        self.assertEqual(t_posts[0].author, "@bob")
        self.assertIn("https://claude.ai/invite/TH999", t_posts[0].text)

    def test_start_py_write_env_updates_preserves_structure(self) -> None:
        import sys
        root = Path(__file__).resolve().parent.parent
        sys.path.insert(0, str(root))
        import start as launcher

        with tempfile.TemporaryDirectory() as tmp:
            tmp_env = Path(tmp) / ".env"
            tmp_example = Path(tmp) / ".env.example"
            tmp_example.write_text(
                "# Header\nTELEGRAM_BOT_TOKEN=placeholder\nPOLL_INTERVAL_SECONDS=30\n",
                encoding="utf-8",
            )
            with patch.object(launcher, "ENV_FILE", tmp_env), patch.object(
                launcher, "ENV_EXAMPLE", tmp_example
            ):
                launcher.write_env_updates(
                    {"TELEGRAM_BOT_TOKEN": "999:ABC", "X_AUTH_TOKEN": "x_tok"}
                )
                parsed = launcher.read_env_dict(tmp_env)
                self.assertEqual(parsed["TELEGRAM_BOT_TOKEN"], "999:ABC")
                self.assertEqual(parsed["X_AUTH_TOKEN"], "x_tok")
                self.assertEqual(parsed["POLL_INTERVAL_SECONDS"], "30")

    def test_parse_bing_rss_xml_for_x_and_threads(self) -> None:
        rss = """<?xml version="1.0" encoding="utf-8" ?>
        <rss version="2.0">
          <channel>
            <item>
              <title>Alice on X: Claude Pass</title>
              <link>https://x.com/alice/status/999111</link>
              <description>Use my link https://claude.ai/referral/BING111</description>
            </item>
            <item>
              <title>Bob on Threads</title>
              <link>https://www.threads.com/@bob/post/D888xyz</link>
              <description>Invite here https://claude.ai/invite/BING222</description>
            </item>
          </channel>
        </rss>
        """
        x_posts = parse_bing_rss_xml(rss, Platform.X)
        self.assertEqual(len(x_posts), 1)
        self.assertEqual(x_posts[0].post_url, "https://x.com/alice/status/999111")
        self.assertIn("BING111", x_posts[0].text)

        t_posts = parse_bing_rss_xml(rss, Platform.THREADS)
        self.assertEqual(len(t_posts), 1)
        self.assertEqual(t_posts[0].post_url, "https://www.threads.com/@bob/post/D888xyz")
        self.assertIn("BING222", t_posts[0].text)

    def test_parse_reddit_rss_and_mirror_submissions(self) -> None:
        atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>t3_abc123</id>
            <title>Free Claude Invite</title>
            <link href="https://www.reddit.com/r/ClaudeAI/comments/abc123/free_claude_invite/" />
            <author><name>/u/charlie</name></author>
            <category term="ClaudeAI" />
            <content type="html">&lt;p&gt;Here &lt;a href="https://claude.ai/referral/RSS777"&gt;link&lt;/a&gt;&lt;/p&gt;</content>
            <updated>2026-12-25T10:00:00+00:00</updated>
          </entry>
        </feed>
        """
        rss_posts = RedditScraper.parse_reddit_rss_xml(atom_xml)
        self.assertEqual(len(rss_posts), 1)
        self.assertEqual(rss_posts[0].post_id, "abc123")
        self.assertEqual(rss_posts[0].author, "u/charlie")
        self.assertIn("https://claude.ai/referral/RSS777", rss_posts[0].candidate_urls)

        mirror_payload = {
            "data": [
                {
                    "id": "m1",
                    "permalink": "/r/Anthropic/comments/m1/share/",
                    "title": "Claude referral",
                    "selftext": "https://claude.ai/invite/MIRROR1",
                    "subreddit": "Anthropic",
                    "author": "dave",
                    "created_utc": 1700000000,
                }
            ]
        }
        mirror_posts = RedditScraper.parse_mirror_submissions(mirror_payload)
        self.assertEqual(len(mirror_posts), 1)
        self.assertEqual(mirror_posts[0].author, "u/dave")
        self.assertIn("https://claude.ai/invite/MIRROR1", mirror_posts[0].text)


class RedditFallbackAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_reddit_403_json_and_404_multi_rss_falls_back_to_mirrors(self) -> None:
        class _DummyResp:
            def __init__(self, status_code: int, text: str = "", json_data=None) -> None:
                self.status_code = status_code
                self.text = text
                self._json = json_data or {}
                self.headers = {}

            def json(self):
                return self._json

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

        class _DummyClient:
            async def get(self, url: str, **kwargs):
                if ".json" in url:
                    return _DummyResp(403)
                if "new.rss" in url:
                    return _DummyResp(404)
                if "search.rss" in url:
                    return _DummyResp(403)
                if "arctic-shift" in url:
                    return _DummyResp(
                        200,
                        json_data={
                            "data": [
                                {
                                    "id": "as1",
                                    "permalink": "/r/ClaudeAI/comments/as1/",
                                    "title": "Referral",
                                    "selftext": "https://claude.ai/referral/AS1",
                                    "subreddit": "ClaudeAI",
                                    "author": "alice",
                                }
                            ]
                        },
                    )
                return _DummyResp(404)

            async def aclose(self) -> None:
                return None

        settings = Settings(telegram_bot_token="tok", resolve_short_urls=False)
        scraper = RedditScraper(settings)
        scraper._client = _DummyClient()  # type: ignore[assignment]

        async def _no_browser() -> list:
            return []

        with patch.object(scraper, "_fetch_via_reddit_browser", new=_no_browser):
            posts = await scraper.fetch_recent_posts()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].post_id, "as1")
        self.assertIn("Arctic Shift", scraper.status_summary()[1])

    async def test_reddit_301_mirror_loop_does_not_hang_and_falls_back_to_pullpush(self) -> None:
        calls: list[str] = []

        class _RedirectResp:
            def __init__(self, status_code: int, json_data=None) -> None:
                self.status_code = status_code
                self.text = ""
                self._json = json_data or {}
                self.headers = {}

            def json(self):
                return self._json

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

        class _LoopClient:
            async def get(self, url: str, **kwargs):
                calls.append(url)
                if ".json" in url:
                    return _RedirectResp(403)
                if "new.rss" in url or "search.rss" in url:
                    return _RedirectResp(404)
                if "arctic-shift" in url:
                    # Ensure follow_redirects=False is passed and return 301
                    return _RedirectResp(301)
                if "pullpush" in url:
                    return _RedirectResp(
                        200,
                        json_data={
                            "data": [
                                {
                                    "id": "pp1",
                                    "permalink": "/r/ClaudeAI/comments/pp1/",
                                    "title": "PullPush post",
                                    "selftext": "https://claude.ai/referral/PP1",
                                    "subreddit": "ClaudeAI",
                                    "author": "eve",
                                }
                            ]
                        },
                    )
                return _RedirectResp(404)

            async def aclose(self) -> None:
                return None

        settings = Settings(telegram_bot_token="tok", resolve_short_urls=False)
        scraper = RedditScraper(settings)
        scraper._client = _LoopClient()  # type: ignore[assignment]

        async def _no_browser() -> list:
            return []

        with patch.object(scraper, "_fetch_via_reddit_browser", new=_no_browser):
            posts = await scraper.fetch_recent_posts()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].post_id, "pp1")
        self.assertIn("PullPush", scraper.status_summary()[1])
        # Arctic Shift should only have been hit once and disabled immediately
        self.assertEqual(sum(1 for u in calls if "arctic-shift" in u), 1)

    def test_tco_html_redirect_and_modern_x_graphql_schema(self) -> None:
        tco_html = (
            '<noscript><META http-equiv="refresh" '
            'content="0;URL=https://claude.ai/referral/l2ZIa999"></noscript>'
            '<script>location.replace("https:\\/\\/claude.ai\\/referral\\/l2ZIa999")</script>'
        )
        self.assertEqual(
            extract_redirect_from_html(tco_html),
            "https://claude.ai/referral/l2ZIa999",
        )

        modern_graphql = {
            "data": {
                "entry": {
                    "__typename": "TweetWithVisibilityResults",
                    "tweet": {
                        "rest_id": "2136304193891963007",
                        "legacy": {
                            "id_str": "2136304193891963007",
                            "full_text": "free claude 7days https://t.co/abc",
                            "entities": {
                                "urls": [
                                    {"expanded_url": "https://claude.ai/referral/l2ZIa999"}
                                ]
                            },
                        },
                        "core": {
                            "user_results": {
                                "result": {
                                    "core": {"screen_name": "mossot4f"}
                                }
                            }
                        },
                    },
                }
            }
        }
        posts = XTwitterScraper._extract_from_graphql(modern_graphql)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].author, "@mossot4f")
        self.assertEqual(posts[0].post_url, "https://x.com/mossot4f/status/2136304193891963007")
        self.assertEqual(posts[0].candidate_urls, ["https://claude.ai/referral/l2ZIa999"])

    def test_unwrap_bing_ck_url(self) -> None:
        import base64

        target = "https://www.threads.com/@abdulwahid9015/post/DhW1Q9jmZJn"
        encoded = base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
        wrapped = f"https://www.bing.com/ck/a?!&&p=123&u=a1{encoded}&ntb=1"
        self.assertEqual(_unwrap_bing_url(wrapped), target)

    def test_x_build_fast_query_combines_url_queries(self) -> None:
        settings = Settings(
            telegram_bot_token="tok",
            search_queries=[
                "https://claude.ai/referral/",
                "claude.ai/referral",
            ],
        )
        scraper = XTwitterScraper(settings)
        self.assertEqual(
            scraper._build_fast_query(),
            "claude.ai/referral",
        )

    def test_x_extracts_url_from_link_preview_card_without_text_url(self) -> None:
        card_only_graphql = {
            "data": {
                "entry": {
                    "__typename": "Tweet",
                    "legacy": {
                        "id_str": "2001",
                        "full_text": "Get the claude code free for 1 week using this link.",
                        "entities": {"urls": []},
                    },
                    "core": {
                        "user_results": {
                            "result": {"core": {"screen_name": "surangasw97"}}
                        }
                    },
                    "card": {
                        "rest_id": "https://t.co/pMNKTpz7aj",
                        "legacy": {
                            "url": "https://t.co/pMNKTpz7aj",
                            "binding_values": [
                                {
                                    "key": "card_url",
                                    "value": {
                                        "type": "STRING",
                                        "string_value": "https://t.co/pMNKTpz7aj",
                                    },
                                }
                            ],
                        },
                    },
                }
            }
        }
        posts = XTwitterScraper._extract_from_graphql(card_only_graphql)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].author, "@surangasw97")
        self.assertIn("https://t.co/pMNKTpz7aj", posts[0].candidate_urls)

    async def test_x_err_http_response_code_failure_triggers_cooldown_and_fallback(self) -> None:
        settings = Settings(
            telegram_bot_token="tok",
            x_auth_token="dummy",
            x_storage_state_path=Path("/nonexistent/x_state.json"),
            fast_mode=True,
            web_search_fallback=True,
            x_scan_home=False,
        )
        scraper = XTwitterScraper(settings)

        class _DummyContext:
            pass

        async def _fake_ctx(*args, **kwargs):
            return _DummyContext()

        async def _fail_live(*args, **kwargs):
            raise RuntimeError(
                "X menolak akses /search (ERR_HTTP_RESPONSE_CODE_FAILURE). Cooldown 60s & pakai fallback."
            )

        class _DummyFallback:
            called = False

            async def fetch(self, client, queries):
                self.called = True
                return []

        dummy_fb = _DummyFallback()
        scraper._ensure_playwright_context = _fake_ctx  # type: ignore[method-assign]
        scraper._scrape_x_live_tab = _fail_live  # type: ignore[method-assign]
        scraper._fallback = dummy_fb  # type: ignore[assignment]

        posts = await scraper._fetch_via_playwright()
        self.assertEqual(posts, [])
        self.assertTrue(dummy_fb.called)


if __name__ == "__main__":
    unittest.main()
