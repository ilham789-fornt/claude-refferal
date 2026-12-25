from __future__ import annotations

import html
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from ..config import Settings
from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost
from .base import BaseScraper, resolve_post_short_urls

HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.IGNORECASE)
TAGS = ("claude", "anthropic", "claudeai")


def _parse_mastodon_content(raw_html: str) -> tuple[str, list[str]]:
    raw = str(raw_html or "")
    links = [html.unescape(u) for u in HREF_RE.findall(raw)]
    cleaned = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"</p>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", html.unescape(cleaned)).strip()
    return cleaned, links


class MastodonScraper(BaseScraper):
    platform = Platform.MASTODON

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._last_fetch_mono: float = 0.0
        self._cursor: int = 0
        self._cooldown_by_instance: dict[str, float] = {}

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.mastodon_enabled:
            return False, "Dinonaktifkan di .env"
        return True, "Aktif (Mastodon Fediverse Public Tag API)"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=float(self.settings.request_timeout_seconds),
                follow_redirects=True,
            )
        return self._client

    @staticmethod
    def parse_statuses(items: list[dict[str, Any]], instance: str = "mastodon.social") -> list[SocialPost]:
        posts: list[SocialPost] = []
        for item in items or []:
            pid = str(item.get("id") or "").strip()
            post_url = str(item.get("url") or item.get("uri") or "").strip()
            if not pid or not post_url:
                continue
            text, links = _parse_mastodon_content(str(item.get("content") or ""))
            account = item.get("account") or {}
            acct = str(account.get("acct") or account.get("username") or "unknown").lstrip("@")
            created_raw = str(item.get("created_at") or "").strip()
            posts.append(
                SocialPost(
                    platform=Platform.MASTODON,
                    post_id=f"{instance}:{pid}",
                    post_url=post_url,
                    author=f"@{acct}",
                    text=text,
                    candidate_urls=links,
                    source_context=instance,
                    created_at=parse_social_timestamp(created_raw) if created_raw else None,
                )
            )
        return posts

    async def fetch_recent_posts(self) -> list[SocialPost]:
        if not self.settings.mastodon_enabled:
            return []
        now = time.monotonic()
        min_interval = float(max(20, self.settings.secondary_scan_interval_seconds))
        if self._last_fetch_mono > 0 and (now - self._last_fetch_mono) < min_interval:
            return []
        self._last_fetch_mono = now

        instances = self.settings.mastodon_instances or ["mastodon.social"]
        tag = TAGS[self._cursor % len(TAGS)]
        raw_inst = instances[(self._cursor // len(TAGS)) % len(instances)]
        instance = raw_inst.removeprefix("https://").removeprefix("http://").rstrip("/")
        self._cursor += 1

        if self._cooldown_by_instance.get(instance, 0.0) > now:
            return []

        url = f"https://{instance}/api/v1/timelines/tag/{quote(tag, safe='')}?limit=20"
        resp = await self._get_client().get(url, headers={"Accept": "application/json"})
        if resp.status_code in {401, 403, 429, 503}:
            self._cooldown_by_instance[instance] = now + 300.0
            return []
        resp.raise_for_status()
        posts = self.parse_statuses(resp.json(), instance=instance)
        if self.settings.resolve_short_urls and posts:
            await resolve_post_short_urls(posts, self._get_client())
        return posts

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
