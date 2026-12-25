import unittest
from datetime import datetime, timedelta, timezone

from claude_referral_bot.extractor import (
    compile_extra_patterns,
    extract_matches_from_post,
    is_post_fresh,
    normalize_referral_url,
    parse_social_timestamp,
    unwrap_redirect_url,
)
from claude_referral_bot.models import Platform, SocialPost


class ExtractorTests(unittest.TestCase):
    def test_extracts_direct_claude_referral_and_strips_punctuation(self) -> None:
        post = SocialPost(
            platform=Platform.REDDIT,
            post_id="abc",
            post_url="https://www.reddit.com/r/ClaudeAI/comments/abc/share/",
            author="u/tester",
            text="Here is my link: https://claude.ai/referral/XYZ12345).",
        )
        matches = extract_matches_from_post(post)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].referral_url, "https://claude.ai/referral/XYZ12345")
        self.assertEqual(matches[0].post_url, post.post_url)

    def test_unwraps_threads_redirect_wrapper(self) -> None:
        wrapped = (
            "https://l.threads.net/?u=https%3A%2F%2Fclaude.ai%2Finvite%2FPASS999"
            "%3Futm_source%3Dthreads&e=AT0"
        )
        unwrapped = unwrap_redirect_url(wrapped)
        self.assertEqual(unwrapped, "https://claude.ai/invite/PASS999?utm_source=threads")
        self.assertEqual(
            normalize_referral_url(wrapped), "https://claude.ai/invite/PASS999"
        )

    def test_ignores_questions_without_referral_url(self) -> None:
        post = SocialPost(
            platform=Platform.X,
            post_id="123",
            post_url="https://x.com/user/status/123",
            author="@user",
            text="Anyone have a claude referral link? Check https://claude.ai/login",
        )
        matches = extract_matches_from_post(post)
        self.assertEqual(matches, [])

    def test_contextual_match_with_non_trivial_path(self) -> None:
        post = SocialPost(
            platform=Platform.THREADS,
            post_id="t1",
            post_url="https://www.threads.com/@dev/post/t1",
            author="@dev",
            text="Sharing my Claude invite pass for free: https://claude.ai/p/my-pass-42",
        )
        matches = extract_matches_from_post(post, strict_url_only=False)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].referral_url, "https://claude.ai/p/my-pass-42")

        strict_matches = extract_matches_from_post(post, strict_url_only=True)
        self.assertEqual(strict_matches, [])

    def test_custom_extra_regex_pattern(self) -> None:
        patterns = compile_extra_patterns([r"https?://claude\.ai/custom-promo/[A-Z0-9]+"])
        post = SocialPost(
            platform=Platform.X,
            post_id="456",
            post_url="https://x.com/user/status/456",
            author="@user",
            text="Claim here https://claude.ai/custom-promo/ABC777",
        )
        matches = extract_matches_from_post(post, extra_patterns=patterns)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].referral_url, "https://claude.ai/custom-promo/ABC777")

    def test_ignores_bare_referral_path_and_truncated_ellipsis(self) -> None:
        meta_ai_post = SocialPost(
            platform=Platform.THREADS,
            post_id="m1",
            post_url="https://www.threads.com/@meta.ai/post/m1",
            author="@meta.ai",
            text="Real, itu program resmi guest pass Claude — 1 link claude.ai/refer…",
            candidate_urls=[
                "https://l.threads.com/?u=http%3A%2F%2Fclaude.ai%2Freferral%2F&e=ABC",
            ],
        )
        self.assertEqual(extract_matches_from_post(meta_ai_post), [])

    def test_is_post_fresh_filters_old_timestamps(self) -> None:
        now = datetime.now(timezone.utc)
        fresh = SocialPost(
            platform=Platform.THREADS,
            post_id="f1",
            post_url="https://threads.com/@a/post/f1",
            author="@a",
            text="fresh",
            created_at=now - timedelta(hours=2),
        )
        stale = SocialPost(
            platform=Platform.THREADS,
            post_id="s1",
            post_url="https://threads.com/@b/post/s1",
            author="@b",
            text="old",
            created_at=now - timedelta(days=3),
        )
        self.assertTrue(is_post_fresh(fresh, max_age_hours=24))
        self.assertFalse(is_post_fresh(stale, max_age_hours=24))

    def test_matches_real_claude_referral_and_drops_threads_header_old_dates(self) -> None:
        now = datetime(2026, 12, 25, 4, 30, tzinfo=timezone.utc)

        fresh_post = SocialPost(
            platform=Platform.THREADS,
            post_id="p_fresh",
            post_url="https://www.threads.com/@abdulwahid9015/post/DhW1Q9jmZJn",
            author="@abdulwahid9015",
            text="abdulwahid9015 3m\nfree trial claude 7hari\nclaude.ai/referral/Hk7QkPu6rQ",
        )
        matches = extract_matches_from_post(fresh_post)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].referral_url, "https://claude.ai/referral/Hk7QkPu6rQ")
        self.assertTrue(is_post_fresh(fresh_post, max_age_minutes=180, now=now))

        # Body '7days' should NOT falsely mark a fresh post as 7 days old
        fresh_7days_body = SocialPost(
            platform=Platform.X,
            post_id="p_x",
            post_url="https://x.com/mossot4f/status/2136304193891963007",
            author="@mossot4f",
            text="free claude 7days\nhttps://claude.ai/referral/Hk7QkPu6rQ",
        )
        self.assertTrue(is_post_fresh(fresh_7days_body, max_age_minutes=180, now=now))

        # Header with '1d' or '12/12/26' must be dropped when max_age_minutes=180
        old_1d = SocialPost(
            platform=Platform.THREADS,
            post_id="p_1d",
            post_url="https://www.threads.com/@user/post/p_1d",
            author="@user",
            text="user 1d\nhttps://claude.ai/referral/OLD123456",
        )
        old_slash = SocialPost(
            platform=Platform.THREADS,
            post_id="p_slash",
            post_url="https://www.threads.com/@its/post/p_slash",
            author="@its",
            text="its 12/12/26\nhttps://claude.ai/referral/OLD789012",
        )
        self.assertFalse(is_post_fresh(old_1d, max_age_minutes=180, now=now))
        self.assertFalse(is_post_fresh(old_slash, max_age_minutes=180, now=now))
        self.assertIsNotNone(parse_social_timestamp("Fri, 25 Dec 2026 03:33:00 GMT", now=now))


if __name__ == "__main__":
    unittest.main()
