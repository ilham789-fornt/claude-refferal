from __future__ import annotations

import html
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import quote_plus, urlparse

from ..config import Settings
from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost
from .base import BaseScraper, resolve_post_short_urls
from .web_fallback import _unwrap_bing_url

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

ATOM_NS = "{http://www.w3.org/2005/Atom}"
HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
HTML_TAG_RE = re.compile(r"<[^>]+>")


class RedditScraper(BaseScraper):
    platform = Platform.REDDIT

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._oauth_token: str | None = None
        self._oauth_expires_at: float = 0.0
        self._cooldown_until: float = 0.0
        self._json_blocked_until: float = 0.0
        self._rss_blocked_until: float = 0.0
        self._sub_rss_unsupported: bool = False
        self._mirror_cooldown_until: float = 0.0
        self._disabled_mirrors: dict[str, float] = {}
        self._pw = None
        self._browser = None
        self._context = None
        self._playwright_unavailable: bool = False
        self._force_headed: bool = False
        self._sub_cursor: int = 0
        self._mirror_sub_cursor: int = 0
        self._last_fetch_mono: float = 0.0
        self._active_mode: str = (
            "Reddit OAuth API"
            if (settings.reddit_client_id and settings.reddit_client_secret)
            else "Reddit Public JSON / Fallback"
        )
        self._query_cursor: int = 0

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.reddit_enabled:
            return False, "Dinonaktifkan di .env"
        return True, f"Aktif ({self._active_mode})"

    def _get_client(self) -> "httpx.AsyncClient":
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(
                timeout=self.settings.request_timeout_seconds,
                headers={
                    "User-Agent": self.settings.reddit_user_agent,
                    "Accept": "application/json, application/atom+xml, text/xml;q=0.9, */*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                follow_redirects=True,
                max_redirects=5,
            )
        return self._client

    async def _get_oauth_headers(self) -> dict[str, str] | None:
        cid = self.settings.reddit_client_id
        secret = self.settings.reddit_client_secret
        if not cid or not secret:
            return None

        now = time.monotonic()
        if self._oauth_token and now < self._oauth_expires_at - 60:
            return {"Authorization": f"Bearer {self._oauth_token}"}

        client = self._get_client()
        resp = await client.post(
            "https://www.reddit.com/api/v1/access_token",
            auth=(cid, secret),
            data={"grant_type": "client_credentials"},
        )
        resp.raise_for_status()
        payload = resp.json()
        self._oauth_token = payload["access_token"]
        self._oauth_expires_at = now + float(payload.get("expires_in", 3600))
        return {"Authorization": f"Bearer {self._oauth_token}"}

    @staticmethod
    def _submission_to_post(item: dict[str, Any]) -> SocialPost | None:
        post_id = str(item.get("id", "")).strip()
        permalink = str(item.get("permalink", "")).strip()
        if not post_id:
            return None
        if permalink:
            post_url = (
                permalink
                if permalink.startswith("http")
                else f"https://www.reddit.com{permalink}"
            )
        else:
            subreddit_raw = str(item.get("subreddit", "")).strip()
            if not subreddit_raw:
                return None
            post_url = f"https://www.reddit.com/r/{subreddit_raw}/comments/{post_id}/"

        title = str(item.get("title", "")).strip()
        selftext = str(item.get("selftext", "")).strip()
        combined_text = f"{title}\n{selftext}".strip() if selftext else title

        candidate_urls: list[str] = []
        for key in ("url_overridden_by_dest", "url"):
            val = str(item.get(key, "")).strip()
            if val and "reddit.com" not in val:
                candidate_urls.append(val)

        subreddit = str(item.get("subreddit", "")).strip()
        author = str(item.get("author", "unknown")).strip()
        created_utc = item.get("created_utc")
        created_at: datetime | None = None
        if created_utc:
            try:
                created_at = datetime.fromtimestamp(float(created_utc), tz=timezone.utc)
            except (TypeError, ValueError):
                created_at = None

        return SocialPost(
            platform=Platform.REDDIT,
            post_id=post_id,
            post_url=post_url,
            author=f"u/{author}" if author and not author.startswith("u/") else author,
            text=combined_text,
            candidate_urls=candidate_urls,
            source_context=f"r/{subreddit}" if subreddit else "",
            created_at=created_at,
        )

    @classmethod
    def parse_listing_payload(cls, payload: dict[str, Any]) -> list[SocialPost]:
        """Parse Reddit listing JSON into SocialPost objects."""
        posts: list[SocialPost] = []
        children = payload.get("data", {}).get("children", [])
        for child in children:
            item = child.get("data") or {}
            post = cls._submission_to_post(item)
            if post is not None:
                posts.append(post)
        return posts

    @classmethod
    def parse_mirror_submissions(cls, payload: dict[str, Any]) -> list[SocialPost]:
        """Parse Arctic Shift / PullPush JSON response into SocialPost objects."""
        posts: list[SocialPost] = []
        for item in payload.get("data", []):
            if isinstance(item, dict):
                post = cls._submission_to_post(item)
                if post is not None:
                    posts.append(post)
        return posts

    @staticmethod
    def parse_reddit_rss_xml(xml_text: str) -> list[SocialPost]:
        """Parse Reddit Atom RSS feed (.rss) into SocialPost objects."""
        posts: list[SocialPost] = []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return []

        for entry in root.findall(f"{ATOM_NS}entry"):
            entry_id = (entry.findtext(f"{ATOM_NS}id") or "").strip().removeprefix("t3_")
            title = (entry.findtext(f"{ATOM_NS}title") or "").strip()
            link_el = entry.find(f"{ATOM_NS}link")
            post_url = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
            if not entry_id or not post_url:
                continue

            author_el = entry.find(f"{ATOM_NS}author")
            author_name = (
                (author_el.findtext(f"{ATOM_NS}name") or "unknown").strip().lstrip("/")
                if author_el is not None
                else "unknown"
            )
            cat_el = entry.find(f"{ATOM_NS}category")
            subreddit = (cat_el.attrib.get("term", "") if cat_el is not None else "").strip()

            raw_content = html.unescape(entry.findtext(f"{ATOM_NS}content") or "")
            candidate_urls = [
                u for u in HREF_RE.findall(raw_content) if "reddit.com" not in u
            ]
            clean_body = " ".join(HTML_TAG_RE.sub(" ", raw_content).split())
            combined_text = f"{title}\n{clean_body}".strip() if clean_body else title

            updated_raw = (entry.findtext(f"{ATOM_NS}updated") or "").strip()
            created_at: datetime | None = None
            if updated_raw:
                try:
                    created_at = datetime.fromisoformat(updated_raw.replace("Z", "+00:00"))
                except ValueError:
                    created_at = None

            posts.append(
                SocialPost(
                    platform=Platform.REDDIT,
                    post_id=entry_id,
                    post_url=post_url,
                    author=author_name if author_name.startswith("u/") else f"u/{author_name}",
                    text=combined_text,
                    candidate_urls=candidate_urls,
                    source_context=f"r/{subreddit}" if subreddit else "",
                    created_at=created_at,
                )
            )
        return posts

    async def _fetch_listing_json(
        self, path: str, params: dict[str, Any]
    ) -> list[SocialPost] | None:
        client = self._get_client()
        oauth_headers = await self._get_oauth_headers()
        base_url = "https://oauth.reddit.com" if oauth_headers else "https://www.reddit.com"

        try:
            resp = await client.get(
                f"{base_url}{path}",
                params=params,
                headers=oauth_headers,
            )
        except Exception as exc:
            self._json_blocked_until = time.monotonic() + 300
            logger.warning(
                "Reddit JSON tidak dapat dijangkau (%s); beralih ke fallback RSS/Mirror.",
                exc,
            )
            return None

        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", "60"))
            self._cooldown_until = time.monotonic() + retry_after
            logger.warning("Reddit rate-limited (429). Cooling down for %ss.", retry_after)
            return []
        if resp.status_code == 403:
            self._json_blocked_until = time.monotonic() + 600
            logger.warning(
                "Reddit JSON diblokir (HTTP 403 Blocked) pada IP/client ini; beralih ke fallback RSS/Mirror."
            )
            return None

        resp.raise_for_status()
        self._active_mode = (
            "Reddit OAuth API" if oauth_headers else "Reddit Public JSON"
        )
        return self.parse_listing_payload(resp.json())

    async def _fetch_rss(self, path: str, params: dict[str, Any]) -> list[SocialPost] | None:
        if time.monotonic() < self._rss_blocked_until:
            return None
        client = self._get_client()
        try:
            resp = await client.get(f"https://www.reddit.com{path}", params=params)
        except Exception:
            self._rss_blocked_until = time.monotonic() + 300
            return None

        if resp.status_code in {403, 429}:
            self._rss_blocked_until = time.monotonic() + 600
            return None
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        self._active_mode = "Reddit Atom RSS"
        return self.parse_reddit_rss_xml(resp.text)

    async def _fetch_mirrors(self, queries: list[str]) -> list[SocialPost]:
        """Fetch recent Reddit posts via Arctic Shift or PullPush public mirrors."""
        now = time.monotonic()
        if now < self._mirror_cooldown_until or not queries:
            return []

        client = self._get_client()
        query = queries[self._query_cursor % len(queries)]
        posts: list[SocialPost] = []

        clean_q = (
            query.removeprefix("https://")
            .removeprefix("http://")
            .rstrip("/")
        )
        endpoints = [
            (
                "Arctic Shift",
                "https://arctic-shift.photon-reddit.com/api/posts/search",
                {"query": clean_q, "limit": 25, "sort": "desc"},
            ),
            (
                "PullPush",
                "https://api.pullpush.io/reddit/search/submission/",
                {"q": clean_q, "size": 25, "sort": "desc"},
            ),
        ]

        for label, url, params in endpoints:
            if now < self._disabled_mirrors.get(label, 0.0):
                continue
            try:
                resp = await client.get(
                    url, params=params, follow_redirects=False, timeout=4.0
                )
                if 300 <= resp.status_code < 400:
                    # Avoid 301/302 redirect loops (e.g. CDN self-redirects)
                    self._disabled_mirrors[label] = now + 1800
                    logger.warning(
                        "Reddit mirror %s mengembalikan redirect %s; menonaktifkan mirror ini 30 menit.",
                        label,
                        resp.status_code,
                    )
                    continue
                if resp.status_code == 200:
                    parsed = self.parse_mirror_submissions(resp.json())
                    self._active_mode = f"Reddit Mirror ({label})"
                    posts.extend(parsed)
                    if parsed:
                        return posts
                elif resp.status_code in {403, 404, 429, 503}:
                    self._disabled_mirrors[label] = now + 600
            except Exception as exc:
                self._disabled_mirrors[label] = now + 600
                logger.debug("Reddit mirror %s failed: %s", label, exc)

        # Final fallback via Bing Search RSS (site:reddit.com)
        try:
            q_expr = clean_q if "/" in clean_q else f'"{clean_q}"'
            bing_resp = await client.get(
                "https://www.bing.com/search",
                params={"q": f"site:reddit.com {q_expr}", "format": "rss", "count": "20"},
                headers={"Accept": "application/rss+xml, application/xml, text/xml"},
            )
            if bing_resp.status_code == 200 and "<rss" in (bing_resp.text or "")[:500].lower():
                root = ET.fromstring(bing_resp.text)
                for item in root.findall("./channel/item"):
                    link = _unwrap_bing_url((item.findtext("link") or "").strip())
                    title = (item.findtext("title") or "").strip()
                    desc = (item.findtext("description") or "").strip()
                    if "reddit.com/" not in link:
                        continue
                    pid = link.rstrip("/").rsplit("/", 1)[-1] or link
                    posts.append(
                        SocialPost(
                            platform=Platform.REDDIT,
                            post_id=pid,
                            post_url=link,
                            author="u/reddit",
                            text=f"{title}\n{desc}".strip(),
                            source_context="bing-index",
                        )
                    )
                self._active_mode = "Reddit via Bing RSS"
                return posts
        except Exception as exc:
            logger.debug("Bing RSS Reddit fallback failed: %s", exc)

        self._mirror_cooldown_until = now + 120
        return posts

    async def fetch_recent_posts(self) -> list[SocialPost]:
        if not self.settings.reddit_enabled:
            return []

        now = time.monotonic()
        if now < self._cooldown_until:
            return []
        if (
            self.settings.fast_mode
            and self.settings.poll_interval_seconds < 20
            and self._last_fetch_mono > 0
            and (now - self._last_fetch_mono)
            < max(30, self.settings.secondary_scan_interval_seconds)
        ):
            return []
        self._last_fetch_mono = now

        collected: dict[str, SocialPost] = {}
        queries = self.settings.search_queries
        use_json = (now >= self._json_blocked_until) or bool(
            self.settings.reddit_client_id and self.settings.reddit_client_secret
        )

        if use_json:
            if self.settings.reddit_subreddits:
                joined = "+".join(self.settings.reddit_subreddits)
                sub_posts = await self._fetch_listing_json(
                    f"/r/{joined}/new.json",
                    params={"limit": 25, "raw_json": 1},
                )
                if sub_posts is None:
                    use_json = False
                else:
                    for p in sub_posts:
                        collected[p.post_id] = p

            if use_json and queries:
                batch_size = len(queries) if self.settings.reddit_client_id else min(2, len(queries))
                for _ in range(batch_size):
                    query = queries[self._query_cursor % len(queries)]
                    self._query_cursor = (self._query_cursor + 1) % len(queries)
                    q_posts = await self._fetch_listing_json(
                        "/search.json",
                        params={
                            "q": f'"{query}"' if "/" in query else query,
                            "sort": "new",
                            "t": "day",
                            "limit": 25,
                            "raw_json": 1,
                        },
                    )
                    if q_posts is None:
                        use_json = False
                        break
                    for p in q_posts:
                        collected[p.post_id] = p

        # Fallback 1: Reddit Atom RSS (subreddits + search.rss)
        rss_search_ok = False
        if not use_json and now >= self._rss_blocked_until:
            if self.settings.reddit_subreddits and not self._sub_rss_unsupported:
                joined = "+".join(self.settings.reddit_subreddits)
                r_posts = await self._fetch_rss(f"/r/{joined}/new.rss", {"limit": 25})
                if r_posts is None:
                    self._sub_rss_unsupported = True
                    # Try top individual subreddit feeds cleanly in case one sub caused 404
                    for sub in self.settings.reddit_subreddits[:2]:
                        ind_posts = await self._fetch_rss(f"/r/{sub}/new.rss", {"limit": 15})
                        if ind_posts:
                            for p in ind_posts:
                                collected[p.post_id] = p
                else:
                    for p in r_posts:
                        collected[p.post_id] = p

            if queries and now >= self._rss_blocked_until:
                query = queries[self._query_cursor % len(queries)]
                q_rss = await self._fetch_rss(
                    "/search.rss",
                    {"q": f'"{query}"' if "/" in query else query, "sort": "new"},
                )
                if q_rss is not None:
                    rss_search_ok = True
                    self._query_cursor = (self._query_cursor + 1) % len(queries)
                    for p in q_rss:
                        collected[p.post_id] = p

        # Fallback 2: Reddit browser DOM (real Chrome passes JS challenge, free/no API key)
        if not use_json and not collected:
            pw_posts = await self._fetch_via_reddit_browser()
            for p in pw_posts:
                collected[p.post_id] = p

            # Fallback 3: Public Reddit mirrors (PullPush) + Bing RSS
            if not collected:
                mirror_posts = await self._fetch_mirrors(queries)
                for p in mirror_posts:
                    collected[p.post_id] = p

            if queries:
                self._query_cursor = (self._query_cursor + 1) % len(queries)
        elif not use_json and queries:
            self._query_cursor = (self._query_cursor + 1) % len(queries)

        posts = list(collected.values())
        if self.settings.resolve_short_urls and posts:
            await resolve_post_short_urls(posts, self._get_client())
        return posts

    DESKTOP_CHROME_UA = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    )

    async def _reset_reddit_browser(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None

    async def _ensure_reddit_context(self) -> Any:
        if self._context is not None:
            return self._context
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        headless = False if self._force_headed else self.settings.playwright_headless
        args = ["--disable-blink-features=AutomationControlled"]
        if headless:
            args.append("--headless=new")
        for channel in ("chrome", "chromium", None):
            try:
                kwargs: dict[str, Any] = {"headless": headless, "args": args}
                if channel is not None:
                    kwargs["channel"] = channel
                self._browser = await self._pw.chromium.launch(**kwargs)
                break
            except Exception:
                continue
        if self._browser is None:
            self._browser = await self._pw.chromium.launch(
                headless=headless, args=args
            )
        self._context = await self._browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="en-US",
            user_agent=self.DESKTOP_CHROME_UA,
        )
        return self._context

    @staticmethod
    def _is_reddit_host(href: str) -> bool:
        try:
            host = (urlparse(href).hostname or "").lower()
        except Exception:
            return True
        return (
            host == "reddit.com"
            or host.endswith(".reddit.com")
            or host.endswith(".redd.it")
            or host.endswith(".redditstatic.com")
            or host.endswith(".redditmedia.com")
        )

    async def _scrape_reddit_subreddits(
        self, context: Any, subs: list[str]
    ) -> list[SocialPost]:
        page = await context.new_page()
        collected: dict[str, SocialPost] = {}
        try:
            for sub in subs:
                items: list[dict[str, Any]] = []
                try:
                    resp = await page.goto(
                        f"https://www.reddit.com/r/{sub}/new/",
                        wait_until="domcontentloaded",
                        timeout=20000,
                    )
                    if resp is not None and resp.status in {403, 429}:
                        continue
                    try:
                        await page.wait_for_selector("shreddit-post", timeout=7000)
                    except Exception:
                        pass
                    try:
                        await page.wait_for_function(
                            "() => document.querySelectorAll('shreddit-post').length >= 5",
                            timeout=4000,
                        )
                    except Exception:
                        pass
                    await page.wait_for_timeout(500)
                    items = await page.evaluate(
                        """
                        () => Array.from(document.querySelectorAll('shreddit-post'))
                            .slice(0, 30)
                            .map(el => ({
                                postUrl: el.getAttribute('content-href') || el.getAttribute('permalink') || '',
                                rawId: el.getAttribute('id') || '',
                                author: el.getAttribute('author') || '',
                                title: el.getAttribute('post-title') || '',
                                sub: el.getAttribute('subreddit-prefixed-name') || el.getAttribute('subreddit-name') || '',
                                created: el.getAttribute('created-timestamp') || '',
                                text: el.innerText || '',
                                links: Array.from(el.querySelectorAll('a[href]')).map(a => a.href),
                            }))
                        """
                    )
                except Exception:
                    continue

                for item in items or []:
                    post_url = str(item.get("postUrl") or "").strip()
                    if post_url.startswith("/"):
                        post_url = f"https://www.reddit.com{post_url}"
                    post_url = post_url.split("?")[0]
                    if not re.match(r"^https?://", post_url, re.I) or "/comments/" not in post_url:
                        continue
                    raw_id = str(item.get("rawId") or "").removeprefix("t3_")
                    post_id = raw_id or (
                        post_url.rstrip("/").split("/comments/")[1].split("/")[0]
                        if "/comments/" in post_url
                        else post_url
                    )
                    if not post_id or post_id in collected:
                        continue

                    author_raw = str(item.get("author") or "unknown").strip()
                    sub_val = str(item.get("sub") or "").strip() or (
                        sub if sub.startswith("r/") else f"r/{sub}"
                    )
                    text_val = str(item.get("text") or item.get("title") or "").strip()
                    candidate_urls: list[str] = []
                    for raw_link in item.get("links") or []:
                        link = str(raw_link)
                        if (
                            re.match(r"^https?://", link, re.I)
                            and not self._is_reddit_host(link)
                            and link not in candidate_urls
                        ):
                            candidate_urls.append(link)

                    collected[post_id] = SocialPost(
                        platform=Platform.REDDIT,
                        post_id=post_id,
                        post_url=post_url,
                        author=author_raw if author_raw.startswith("u/") else f"u/{author_raw}",
                        text=text_val,
                        candidate_urls=candidate_urls,
                        source_context=sub_val,
                        created_at=(
                            parse_social_timestamp(str(item.get("created", "")))
                            if item.get("created")
                            else None
                        ),
                    )
        finally:
            try:
                await page.close()
            except Exception:
                pass
        return list(collected.values())

    async def _fetch_via_reddit_browser(self) -> list[SocialPost]:
        subs = list(self.settings.reddit_subreddits or [])
        if not subs or self._playwright_unavailable:
            return []
        chosen = [subs[0]]
        if len(subs) > 1:
            chosen.append(subs[1 + (self._sub_cursor % (len(subs) - 1))])
            self._sub_cursor += 1

        try:
            posts = await self._scrape_reddit_subreddits(
                await self._ensure_reddit_context(), chosen
            )
            has_display = bool(
                os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
            )
            if (
                not posts
                and not self._force_headed
                and self.settings.playwright_headless
                and has_display
            ):
                logger.warning(
                    "Reddit headless tidak mendapat postingan (JS challenge); beralih otomatis ke Chromium desktop non-headless..."
                )
                self._force_headed = True
                await self._reset_reddit_browser()
                posts = await self._scrape_reddit_subreddits(
                    await self._ensure_reddit_context(), chosen
                )
            if posts:
                self._active_mode = "Reddit Playwright (Chrome)"
            return posts
        except Exception as exc:
            msg = str(exc)
            if any(
                marker in msg
                for marker in (
                    "Playwright",
                    "Executable",
                    "No module named",
                    "missing dependencies",
                )
            ):
                self._playwright_unavailable = True
                logger.warning(
                    "Reddit Playwright/Chrome tidak tersedia (%s); beralih ke mirror publik.",
                    msg.splitlines()[0] if msg else type(exc).__name__,
                )
            else:
                logger.warning("Reddit Playwright scrape gagal: %s", msg)
            return []

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        await self._reset_reddit_browser()
