#!/usr/bin/env python3
"""
Diagnostik cepat untuk semua scraper & agent (X, Threads, Reddit, Bluesky, HN, Mastodon, GitHub, Gemini AI).
Jalankan: python3 start.py --diagnose
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

from claude_referral_bot.config import Settings  # noqa: E402
from claude_referral_bot.extractor import (  # noqa: E402
    compile_extra_patterns,
    extract_matches_from_post,
    is_post_fresh,
)
from claude_referral_bot.gemini_agent import (  # noqa: E402
    GeminiAgent,
    GeminiWebDiscoveryScraper,
)
from claude_referral_bot.scrapers import (  # noqa: E402
    BlueskyScraper,
    GitHubScraper,
    HackerNewsScraper,
    MastodonScraper,
    RedditScraper,
    ThreadsScraper,
    XTwitterScraper,
)


async def run_diagnose() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = Settings.from_env(ROOT_DIR / ".env")
    extra_patterns = compile_extra_patterns(settings.extra_referral_regex)
    gemini_agent = GeminiAgent(settings)

    scrapers = [
        XTwitterScraper(settings),
        ThreadsScraper(settings),
        RedditScraper(settings),
        BlueskyScraper(settings),
        HackerNewsScraper(settings),
        MastodonScraper(settings),
        GitHubScraper(settings),
        GeminiWebDiscoveryScraper(gemini_agent),
    ]

    print("\n=== Diagnostik Multi-Agent Claude Referral Bot ===")
    print(f"Query aktif: {settings.search_queries}")
    print(f"Batas umur post: {settings.max_post_age_minutes} menit")
    _, ai_desc = gemini_agent.extractor_status_summary()
    print(f"Gemini AI Extractor: {ai_desc}\n")

    for scraper in scrapers:
        ready, mode = scraper.status_summary()
        print(f"--- {scraper.platform.label} ---")
        print(f"Mode: {mode} (ready={ready})")
        if not ready:
            continue
        try:
            posts = await asyncio.wait_for(scraper.fetch_recent_posts(), timeout=45.0)
            fresh_posts = [
                p
                for p in posts
                if is_post_fresh(
                    p,
                    max_age_hours=settings.max_post_age_hours,
                    max_age_minutes=settings.max_post_age_minutes,
                )
            ]
            print(
                f"Post diambil: {len(posts)} (Fresh <= {settings.max_post_age_minutes}m: {len(fresh_posts)})"
            )
            match_count = 0
            for idx, post in enumerate(fresh_posts[:8], start=1):
                matches = extract_matches_from_post(
                    post,
                    strict_url_only=settings.referral_strict_url_only,
                    extra_patterns=extra_patterns,
                )
                if not matches:
                    matches = await gemini_agent.extract_matches_from_post(
                        post,
                        strict_url_only=settings.referral_strict_url_only,
                        extra_patterns=extra_patterns,
                    )
                match_count += len(matches)
                preview = " ".join(post.text.split())[:100]
                ts_label = post.created_at.isoformat() if post.created_at else "unknown"
                print(f"  [{idx}] {post.author} | {ts_label} | {post.post_url}")
                print(f"      text: {preview}")
                if post.candidate_urls:
                    print(f"      urls: {post.candidate_urls[:3]}")
                if matches:
                    print(f"      MATCH: {[m.referral_url for m in matches]}")
            print(f"Total referral match fresh dari batch ini: {match_count}\n")
        except Exception as exc:
            print(f"ERROR: {exc}\n")
        finally:
            await scraper.close()

    await gemini_agent.close()


if __name__ == "__main__":
    asyncio.run(run_diagnose())
