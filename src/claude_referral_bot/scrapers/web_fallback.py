from __future__ import annotations

import base64
import logging
import time
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlparse

from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

DDG_ANTIBOT_MARKERS = (
    "anomaly-modal",
    "bots use duckduckgo",
    "please complete the following challenge",
    "cc=captcha",
    "g-recaptcha",
)


class _DuckDuckGoParser(HTMLParser):
    """Extract search result titles, hrefs, and snippets from DuckDuckGo HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[tuple[str, str, str]] = []
        self._in_link = False
        self._in_snippet = False
        self._current_href = ""
        self._current_title: list[str] = []
        self._current_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""
        if tag == "a" and "result__a" in cls:
            if self._current_href:
                self.results.append(
                    (
                        self._current_href,
                        "".join(self._current_title).strip(),
                        "".join(self._current_snippet).strip(),
                    )
                )
            self._in_link = True
            self._current_href = attr_map.get("href") or ""
            self._current_title = []
            self._current_snippet = []
        elif tag in {"a", "div", "span"} and "result__snippet" in cls:
            self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
        elif tag in {"a", "div", "span"} and self._in_snippet:
            self._in_snippet = False

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._current_title.append(data)
        elif self._in_snippet:
            self._current_snippet.append(data)

    def finalize(self) -> list[tuple[str, str, str]]:
        if self._current_href:
            self.results.append(
                (
                    self._current_href,
                    "".join(self._current_title).strip(),
                    "".join(self._current_snippet).strip(),
                )
            )
            self._current_href = ""
        return self.results


def _unwrap_ddg_href(raw_href: str) -> str:
    href = raw_href.strip()
    if href.startswith("//"):
        href = f"https:{href}"
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


def _unwrap_bing_url(raw_url: str) -> str:
    url = raw_url.strip()
    parsed = urlparse(url)
    if "bing.com" in parsed.netloc.lower() and parsed.path.startswith("/ck/a"):
        u_vals = parse_qs(parsed.query).get("u")
        if u_vals:
            token = u_vals[0]
            if token.startswith("a1"):
                b64 = token[2:]
                b64 += "=" * (-len(b64) % 4)
                try:
                    decoded = base64.urlsafe_b64decode(b64.encode("ascii")).decode(
                        "utf-8", errors="ignore"
                    )
                    if decoded.startswith(("http://", "https://")):
                        return decoded
                except Exception:
                    pass
    return url


def _build_social_post_from_result(
    raw_url: str,
    title: str,
    snippet: str,
    platform: Platform,
    pub_date: str = "",
) -> SocialPost | None:
    url = _unwrap_bing_url(raw_url).split("?")[0].strip()
    if not url:
        return None
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")

    if platform == Platform.X:
        if host not in {"x.com", "twitter.com"} or "/status/" not in parsed.path:
            return None
        canonical = url.replace("://twitter.com/", "://x.com/").replace(
            "://www.twitter.com/", "://x.com/"
        )
        parts = canonical.split("/status/")
        post_id = parts[-1].split("/")[0]
        author = "@" + parts[0].rstrip("/").rsplit("/", 1)[-1]
    elif platform == Platform.THREADS:
        if host not in {"threads.com", "threads.net"} or "/post/" not in parsed.path:
            return None
        canonical = url
        post_id = canonical.rstrip("/").rsplit("/", 1)[-1]
        author = (
            "@" + canonical.split("/@", 1)[1].split("/", 1)[0]
            if "/@" in canonical
            else "unknown"
        )
    else:
        return None

    return SocialPost(
        platform=platform,
        post_id=post_id,
        post_url=canonical,
        author=author,
        text=f"{title}\n{snippet}".strip(),
        source_context="web-index",
        created_at=parse_social_timestamp(pub_date) if pub_date else None,
    )


def parse_duckduckgo_html(html_text: str, platform: Platform) -> list[SocialPost]:
    """Parse DuckDuckGo HTML results into SocialPost objects for X or Threads."""
    parser = _DuckDuckGoParser()
    parser.feed(html_text)
    parser.close()

    posts: list[SocialPost] = []
    seen_urls: set[str] = set()
    for raw_href, title, snippet in parser.finalize():
        url = _unwrap_ddg_href(raw_href)
        post = _build_social_post_from_result(url, title, snippet, platform)
        if post and post.post_url not in seen_urls:
            seen_urls.add(post.post_url)
            posts.append(post)
    return posts


def parse_bing_rss_xml(xml_text: str, platform: Platform) -> list[SocialPost]:
    """Parse Bing Search RSS XML results into SocialPost objects for X or Threads."""
    posts: list[SocialPost] = []
    seen_urls: set[str] = set()
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        description = (item.findtext("description") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        post = _build_social_post_from_result(
            link, title, description, platform, pub_date=pub_date
        )
        if post and post.post_url not in seen_urls:
            seen_urls.add(post.post_url)
            posts.append(post)
    return posts


class WebIndexFallback:
    """Rate-limited public search fallback (Bing RSS -> DuckDuckGo) for unauthenticated X/Threads."""

    def __init__(self, platform: Platform, min_interval_seconds: int = 25) -> None:
        self.platform = platform
        self.min_interval_seconds = min_interval_seconds
        self._last_run_mono: float = 0.0
        self._ddg_disabled_until: float = 0.0
        self._bing_cooldown_until: float = 0.0
        self._query_cursor: int = 0

    async def _fetch_bing_rss(
        self, client: "httpx.AsyncClient", full_query: str
    ) -> list[SocialPost] | None:
        now = time.monotonic()
        if now < self._bing_cooldown_until:
            return None
        try:
            resp = await client.get(
                "https://www.bing.com/search",
                params={"q": full_query, "format": "rss", "count": "20"},
                headers={"Accept": "application/rss+xml, application/xml, text/xml"},
            )
            if resp.status_code in {403, 429, 503}:
                self._bing_cooldown_until = now + 300
                return None
            resp.raise_for_status()
            if "<rss" not in (resp.text or "")[:500].lower():
                return None
            return parse_bing_rss_xml(resp.text, self.platform)
        except Exception as exc:
            self._bing_cooldown_until = now + 180
            logger.debug("Bing RSS fallback error on %s: %s", self.platform.value, exc)
            return None

    async def _fetch_duckduckgo(
        self, client: "httpx.AsyncClient", full_query: str
    ) -> list[SocialPost] | None:
        now = time.monotonic()
        if now < self._ddg_disabled_until:
            return None
        try:
            resp = await client.post(
                "https://html.duckduckgo.com/html/",
                data={"q": full_query},
                headers={
                    "Referer": "https://html.duckduckgo.com/",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
        except Exception as exc:
            # Handle ISP DNS hijacking / SSL hostname mismatch cleanly without crashing the 30s loop
            self._ddg_disabled_until = now + 1800
            logger.warning(
                "DuckDuckGo tidak dapat diakses pada jaringan ini (%s). "
                "Kemungkinan DNS/ISP memblokir duckduckgo.com; beralih ke Bing/mode lain.",
                exc,
            )
            return None

        if resp.status_code in {403, 429, 503}:
            self._ddg_disabled_until = now + 300
            return None

        body = resp.text or ""
        if any(marker in body.lower() for marker in DDG_ANTIBOT_MARKERS):
            self._ddg_disabled_until = now + 600
            return None

        return parse_duckduckgo_html(body, self.platform)

    async def fetch(
        self, client: "httpx.AsyncClient", queries: list[str]
    ) -> list[SocialPost]:
        if not queries:
            return []

        now = time.monotonic()
        if self._last_run_mono and (now - self._last_run_mono) < self.min_interval_seconds:
            return []

        query = queries[self._query_cursor % len(queries)]
        self._query_cursor = (self._query_cursor + 1) % len(queries)
        self._last_run_mono = now

        site_filter = (
            "site:x.com"
            if self.platform == Platform.X
            else "(site:threads.com OR site:threads.net)"
        )
        clean_q = (
            query.removeprefix("https://")
            .removeprefix("http://")
            .rstrip("/")
        )
        query_expr = clean_q if "/" in clean_q else f'"{clean_q}"'
        full_query = f"{site_filter} {query_expr}"

        bing_posts = await self._fetch_bing_rss(client, full_query)
        if bing_posts is not None:
            return bing_posts

        ddg_posts = await self._fetch_duckduckgo(client, full_query)
        if ddg_posts is not None:
            return ddg_posts

        return []
