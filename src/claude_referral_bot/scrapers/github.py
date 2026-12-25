from __future__ import annotations

import time
from typing import Any

import httpx

from ..config import Settings
from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost
from .base import BaseScraper, resolve_post_short_urls


class GitHubScraper(BaseScraper):
    platform = Platform.GITHUB

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._last_fetch_mono: float = 0.0
        self._cooldown_until_mono: float = 0.0
        self._query_cursor: int = 0

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.github_enabled:
            return False, "Dinonaktifkan di .env"
        if self.settings.github_token:
            return True, "Aktif (GitHub Search API + Token)"
        return True, "Aktif (GitHub Public Issues Search)"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=float(self.settings.request_timeout_seconds),
                follow_redirects=True,
            )
        return self._client

    @staticmethod
    def parse_issues(payload: dict[str, Any]) -> list[SocialPost]:
        posts: list[SocialPost] = []
        for item in payload.get("items") or []:
            pid = str(item.get("id") or "").strip()
            post_url = str(item.get("html_url") or "").strip()
            if not pid or not post_url:
                continue
            title = str(item.get("title") or "").strip()
            body = str(item.get("body") or "").strip()
            login = str((item.get("user") or {}).get("login") or "unknown")
            created_raw = str(item.get("created_at") or "").strip()
            posts.append(
                SocialPost(
                    platform=Platform.GITHUB,
                    post_id=pid,
                    post_url=post_url,
                    author=f"@{login}",
                    text="\n".join(part for part in (title, body) if part),
                    candidate_urls=[],
                    source_context="github-issue",
                    created_at=parse_social_timestamp(created_raw) if created_raw else None,
                )
            )
        return posts

    async def fetch_recent_posts(self) -> list[SocialPost]:
        if not self.settings.github_enabled:
            return []
        now = time.monotonic()
        if now < self._cooldown_until_mono:
            return []

        min_interval = 20.0 if self.settings.github_token else 45.0
        if self._last_fetch_mono > 0 and (now - self._last_fetch_mono) < min_interval:
            return []
        self._last_fetch_mono = now

        queries = self.settings.search_queries or ["claude.ai/referral"]
        raw_q = str(queries[self._query_cursor % len(queries)] or "claude.ai/referral")
        self._query_cursor = (self._query_cursor + 1) % len(queries)
        clean_q = raw_q.removeprefix("https://").removeprefix("http://").rstrip("/")

        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "ClaudeReferralMonitor/1.0",
        }
        if self.settings.github_token:
            headers["Authorization"] = f"Bearer {self.settings.github_token}"

        resp = await self._get_client().get(
            "https://api.github.com/search/issues",
            params={
                "q": f'"{clean_q}"',
                "sort": "created",
                "order": "desc",
                "per_page": "15",
            },
            headers=headers,
        )
        if resp.status_code in {403, 429}:
            self._cooldown_until_mono = now + 120.0
            return []
        resp.raise_for_status()
        posts = self.parse_issues(resp.json())
        if self.settings.resolve_short_urls and posts:
            await resolve_post_short_urls(posts, self._get_client())
        return posts

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
