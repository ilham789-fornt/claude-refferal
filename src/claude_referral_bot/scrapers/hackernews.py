from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from ..config import Settings
from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost
from .base import BaseScraper, resolve_post_short_urls

HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.IGNORECASE)


def _html_to_text_and_links(raw_html: str) -> tuple[str, list[str]]:
    raw = str(raw_html or "")
    links = [html.unescape(u) for u in HREF_RE.findall(raw)]
    cleaned = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"</p>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", html.unescape(cleaned)).strip()
    return cleaned, links


class HackerNewsScraper(BaseScraper):
    platform = Platform.HACKERNEWS

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._last_fetch_mono: float = 0.0
        self._query_cursor: int = 0

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.hackernews_enabled:
            return False, "Dinonaktifkan di .env"
        return True, "Aktif (HN Algolia Real-Time API)"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=float(self.settings.request_timeout_seconds),
                follow_redirects=True,
            )
        return self._client

    @staticmethod
    def parse_hits(payload: dict[str, Any]) -> list[SocialPost]:
        posts: list[SocialPost] = []
        for hit in payload.get("hits") or []:
            obj_id = str(hit.get("objectID") or "").strip()
            if not obj_id:
                continue
            html_body = str(hit.get("comment_text") or hit.get("story_text") or "")
            body_text, links = _html_to_text_and_links(html_body)
            title = str(hit.get("title") or "").strip()
            hit_url = str(hit.get("url") or "").strip()
            if hit_url and "news.ycombinator.com" not in hit_url:
                links.insert(0, hit_url)

            combined = "\n".join(part for part in (title, body_text, hit_url) if part)
            created_at = None
            if hit.get("created_at_i"):
                try:
                    created_at = datetime.fromtimestamp(float(hit["created_at_i"]), tz=timezone.utc)
                except Exception:
                    created_at = None
            elif hit.get("created_at"):
                created_at = parse_social_timestamp(str(hit["created_at"]))

            tags = hit.get("_tags") or []
            author = f"hn/{hit['author']}" if hit.get("author") else "hn/unknown"
            posts.append(
                SocialPost(
                    platform=Platform.HACKERNEWS,
                    post_id=obj_id,
                    post_url=f"https://news.ycombinator.com/item?id={obj_id}",
                    author=author,
                    text=combined,
                    candidate_urls=links,
                    source_context="comment" if "comment" in tags else "story",
                    created_at=created_at,
                )
            )
        return posts

    async def fetch_recent_posts(self) -> list[SocialPost]:
        if not self.settings.hackernews_enabled:
            return []
        now = time.monotonic()
        min_interval = float(max(20, self.settings.secondary_scan_interval_seconds))
        if self._last_fetch_mono > 0 and (now - self._last_fetch_mono) < min_interval:
            return []
        self._last_fetch_mono = now

        queries = self.settings.search_queries or ["claude.ai/referral"]
        raw_q = str(queries[self._query_cursor % len(queries)] or "claude.ai/referral")
        self._query_cursor = (self._query_cursor + 1) % len(queries)
        clean_q = raw_q.removeprefix("https://").removeprefix("http://").rstrip("/")

        resp = await self._get_client().get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={
                "query": clean_q,
                "tags": "(story,comment)",
                "hitsPerPage": "20",
            },
        )
        resp.raise_for_status()
        posts = self.parse_hits(resp.json())
        if self.settings.resolve_short_urls and posts:
            await resolve_post_short_urls(posts, self._get_client())
        return posts

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
