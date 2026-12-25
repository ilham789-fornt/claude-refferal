from __future__ import annotations

import asyncio
import html
import logging
import re
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from ..extractor import extract_candidate_urls, is_short_link, unwrap_redirect_url
from ..models import Platform, SocialPost

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)


class BaseScraper(ABC):
    platform: Platform

    @abstractmethod
    def status_summary(self) -> tuple[bool, str]:
        """Return (is_ready, mode_or_reason_description)."""

    @abstractmethod
    async def fetch_recent_posts(self) -> list[SocialPost]:
        """Fetch recent public posts matching Claude referral queries."""

    async def close(self) -> None:
        """Release underlying HTTP or browser resources."""
        return None


META_REFRESH_RE = re.compile(
    r'http-equiv=["\']?refresh["\']?[^>]*content=["\'][^"\']*url=([^"\'>\s]+)',
    re.IGNORECASE,
)
JS_REPLACE_RE = re.compile(
    r'location\.replace\(\s*["\']([^"\']+)["\']\s*\)',
    re.IGNORECASE,
)
_SHORT_URL_CACHE: dict[str, str] = {}
_SHORT_URL_CACHE_MAX = 2000


def extract_redirect_from_html(body: str) -> str | None:
    """Extract target URL from t.co-style meta-refresh or JS location.replace HTML."""
    for pattern in (META_REFRESH_RE, JS_REPLACE_RE):
        match = pattern.search(body)
        if match:
            raw = html.unescape(match.group(1)).replace(r"\/", "/").strip("'\" ")
            if raw.startswith(("http://", "https://")):
                return unwrap_redirect_url(raw)
    return None


async def _resolve_single_url(
    url: str, client: "httpx.AsyncClient", semaphore: asyncio.Semaphore
) -> str:
    async with semaphore:
        try:
            # Non-browser UA prompts t.co and many shorteners to return direct HTTP 301 Location
            headers = {"User-Agent": "curl/8.5.0"}
            resp = await client.get(url, headers=headers, follow_redirects=True)
            final_url = unwrap_redirect_url(str(resp.url))
            if not is_short_link(final_url):
                return final_url

            if resp.text:
                extracted = extract_redirect_from_html(resp.text[:4096])
                if extracted:
                    return extracted
            return final_url
        except Exception as exc:
            logger.debug("Failed to resolve short URL %s: %s", url, exc)
            return url


async def resolve_post_short_urls(
    posts: list[SocialPost],
    client: "httpx.AsyncClient",
    max_concurrency: int = 5,
) -> None:
    """Resolve short links (t.co, bit.ly, etc.) in candidate_urls/text in place."""
    to_resolve: set[str] = set()
    post_candidates: list[tuple[SocialPost, list[str]]] = []

    for post in posts:
        candidates = extract_candidate_urls(post.text, post.candidate_urls)
        post_candidates.append((post, candidates))
        for url in candidates:
            if is_short_link(url) and url not in _SHORT_URL_CACHE:
                to_resolve.add(url)

    if to_resolve:
        semaphore = asyncio.Semaphore(max_concurrency)
        urls_list = list(to_resolve)
        resolved_list = await asyncio.gather(
            *(_resolve_single_url(u, client, semaphore) for u in urls_list)
        )
        if len(_SHORT_URL_CACHE) > _SHORT_URL_CACHE_MAX:
            _SHORT_URL_CACHE.clear()
        for short_u, final_u in zip(urls_list, resolved_list):
            _SHORT_URL_CACHE[short_u] = final_u

    for post, candidates in post_candidates:
        expanded: list[str] = list(post.candidate_urls)
        seen = set(expanded)
        for url in candidates:
            final_url = _SHORT_URL_CACHE.get(url, url)
            if final_url not in seen:
                seen.add(final_url)
                expanded.append(final_url)
        post.candidate_urls = expanded
