from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote_plus

from ..config import Settings
from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost
from .base import BaseScraper, resolve_post_short_urls
from .web_fallback import WebIndexFallback

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)


class ThreadsScraper(BaseScraper):
    platform = Platform.THREADS

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._pw = None
        self._browser = None
        self._context = None
        self._live_pages: dict[str, Any] = {}
        self._last_secondary_mono: float = 0.0
        self._query_cursor: int = 0
        self._playwright_unavailable: bool = False
        self._fallback = WebIndexFallback(Platform.THREADS)

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.threads_enabled:
            return False, "Dinonaktifkan di .env"
        if self.settings.threads_access_token:
            return True, "Aktif (Threads Graph API)"
        if self.settings.threads_storage_state_path.exists():
            return True, f"Aktif (Playwright session: {self.settings.threads_storage_state_path})"
        if self.settings.threads_sessionid:
            return True, "Aktif (Playwright via THREADS_SESSIONID cookie)"
        if self.settings.threads_username and self.settings.threads_password:
            return True, "Aktif (Playwright via THREADS_USERNAME login)"
        if self.settings.web_search_fallback:
            return (
                True,
                "Mode Fallback (Web Index — isi akun/cookie Threads di .env untuk live 30s)",
            )
        return (
            False,
            "Belum dikonfigurasi (isi THREADS_SESSIONID, THREADS_ACCESS_TOKEN, atau jalankan save_auth_cookies.py threads)",
        )

    def _get_client(self) -> "httpx.AsyncClient":
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(
                timeout=self.settings.request_timeout_seconds,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/131.0.0.0 Safari/537.36"},
                follow_redirects=True,
                max_redirects=5,
            )
        return self._client

    async def _fetch_via_api(self) -> list[SocialPost]:
        client = self._get_client()
        queries = self.settings.search_queries
        if not queries:
            return []

        query = queries[self._query_cursor % len(queries)]
        self._query_cursor = (self._query_cursor + 1) % len(queries)

        resp = await client.get(
            "https://graph.threads.net/v1.0/keyword_search",
            params={
                "q": query,
                "search_type": "RECENT",
                "fields": "id,text,permalink,timestamp,username",
                "access_token": self.settings.threads_access_token,
            },
        )
        resp.raise_for_status()
        payload = resp.json()

        posts: list[SocialPost] = []
        for item in payload.get("data", []):
            post_id = str(item.get("id", "")).strip()
            permalink = str(item.get("permalink", "")).strip()
            if not post_id or not permalink:
                continue
            username = str(item.get("username", "unknown")).strip()
            ts_raw = item.get("timestamp")
            created_at = (
                datetime.fromisoformat(ts_raw.replace("Z", "+00:00")) if ts_raw else None
            )
            posts.append(
                SocialPost(
                    platform=Platform.THREADS,
                    post_id=post_id,
                    post_url=permalink,
                    author=f"@{username.lstrip('@')}",
                    text=str(item.get("text", "")),
                    created_at=created_at,
                )
            )
        return posts

    DESKTOP_CHROME_UA = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    )

    async def _launch_browser(self, pw: Any) -> Any:
        args = ["--disable-blink-features=AutomationControlled"]
        if self.settings.playwright_headless:
            args.append("--headless=new")
        for channel in ("chrome", "chromium", None):
            try:
                kwargs: dict[str, Any] = {
                    "headless": self.settings.playwright_headless,
                    "args": args,
                }
                if channel is not None:
                    kwargs["channel"] = channel
                return await pw.chromium.launch(**kwargs)
            except Exception:
                continue
        return await pw.chromium.launch(headless=self.settings.playwright_headless, args=args)

    async def _ensure_playwright_context(self) -> Any:
        if self._context is not None:
            return self._context
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self._browser = await self._launch_browser(self._pw)
        if self.settings.threads_storage_state_path.exists():
            self._context = await self._browser.new_context(
                storage_state=str(self.settings.threads_storage_state_path),
                viewport={"width": 1280, "height": 900},
                user_agent=self.DESKTOP_CHROME_UA,
            )
        else:
            self._context = await self._browser.new_context(
                viewport={"width": 1280, "height": 900},
                user_agent=self.DESKTOP_CHROME_UA,
            )
            await self._context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            if self.settings.threads_sessionid:
                cookies: list[dict[str, Any]] = []
                for domain in (".threads.com", ".threads.net"):
                    cookies.append(
                        {
                            "name": "sessionid",
                            "value": self.settings.threads_sessionid,
                            "domain": domain,
                            "path": "/",
                            "httpOnly": True,
                            "secure": True,
                            "sameSite": "None",
                        }
                    )
                    if self.settings.threads_csrftoken:
                        cookies.append(
                            {
                                "name": "csrftoken",
                                "value": self.settings.threads_csrftoken,
                                "domain": domain,
                                "path": "/",
                                "secure": True,
                                "sameSite": "Lax",
                            }
                        )
                    if self.settings.threads_ds_user_id:
                        cookies.append(
                            {
                                "name": "ds_user_id",
                                "value": self.settings.threads_ds_user_id,
                                "domain": domain,
                                "path": "/",
                                "secure": True,
                                "sameSite": "Lax",
                            }
                        )
                await self._context.add_cookies(cookies)
            elif self.settings.threads_username and self.settings.threads_password:
                await self._login_with_credentials(self._context)
        return self._context

    async def _login_with_credentials(self, context: Any) -> None:
        """Attempt standard Threads/Instagram form login; stop if 2FA/CAPTCHA appears."""
        page = await context.new_page()
        try:
            await page.goto(
                "https://www.threads.com/login",
                wait_until="domcontentloaded",
                timeout=25000,
            )
            user_input = page.locator(
                'input[placeholder*="Username"], input[placeholder*="phone"], input[name="username"]'
            ).first
            await user_input.wait_for(timeout=15000)
            await user_input.fill(self.settings.threads_username or "")

            pwd_input = page.locator('input[type="password"], input[name="password"]').first
            await pwd_input.wait_for(timeout=10000)
            await pwd_input.fill(self.settings.threads_password or "")
            await pwd_input.press("Enter")
            await page.wait_for_timeout(5000)

            body_after = (await page.inner_text("body")).lower()
            if any(
                kw in body_after
                for kw in ("two-factor", "security code", "captcha", "confirm you're human")
            ):
                raise RuntimeError(
                    "Login Threads meminta verifikasi 2FA/CAPTCHA. "
                    "Silakan isi cookie THREADS_SESSIONID di .env."
                )

            if "/login" in page.url.lower():
                raise RuntimeError(
                    "Login Threads gagal (masih di halaman login). Periksa THREADS_USERNAME/THREADS_PASSWORD atau gunakan cookie THREADS_SESSIONID."
                )

            self.settings.threads_storage_state_path.parent.mkdir(parents=True, exist_ok=True)
            await context.storage_state(path=str(self.settings.threads_storage_state_path))
            logger.info(
                "Login Threads berhasil dan session disimpan ke %s",
                self.settings.threads_storage_state_path,
            )
        finally:
            await page.close()

    async def _scrape_threads_url(
        self, context: Any, target_url: str, label: str, click_recent: bool = False
    ) -> list[SocialPost]:
        page = await context.new_page()
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            try:
                await page.wait_for_selector('a[href*="/post/"]', timeout=10000)
            except Exception:
                pass

            if "/login" in page.url.lower():
                raise RuntimeError(
                    "Session Threads kedaluwarsa (redirect ke login). "
                    "Perbarui THREADS_SESSIONID atau THREADS_USERNAME/THREADS_PASSWORD di .env."
                )

            if click_recent:
                recent_candidates = [
                    page.get_by_role("tab", name=re.compile(r"^(Recent|Terbaru)$", re.I)).first,
                    page.locator('a[href*="filter=recent"]').first,
                    page.get_by_text("Recent", exact=True).first,
                    page.get_by_text("Terbaru", exact=True).first,
                ]
                for tab_loc in recent_candidates:
                    try:
                        if await tab_loc.count() > 0:
                            await tab_loc.click(timeout=3000)
                            await page.wait_for_timeout(2000)
                            break
                    except Exception:
                        continue

            await page.wait_for_timeout(1200)

            cards = await page.eval_on_selector_all(
                'a[href*="/post/"]',
                """
                (anchors) => {
                    const seen = new Set();
                    const results = [];
                    for (const a of anchors) {
                        const href = (a.href || '').split('?')[0];
                        if (!href || seen.has(href)) continue;
                        seen.add(href);
                        const container = a.closest('div[data-pressable-container="true"]')
                            || a.closest('article')
                            || a.parentElement?.parentElement?.parentElement;
                        if (!container) continue;
                        const timeEl = container.querySelector('time')
                            || container.parentElement?.querySelector('time');
                        const links = Array.from(container.querySelectorAll('a[href]')).map(x => x.href);
                        results.push({
                            href,
                            text: container.innerText || '',
                            datetime: timeEl ? (timeEl.getAttribute('datetime') || '') : '',
                            timeText: timeEl ? (timeEl.innerText || timeEl.textContent || '') : '',
                            links
                        });
                        if (results.length >= 25) break;
                    }
                    return results;
                }
                """,
            )
            posts: list[SocialPost] = []
            for card in cards:
                href = str(card.get("href", "")).strip()
                if "/post/" not in href:
                    continue
                post_id = href.rstrip("/").rsplit("/", 1)[-1]
                author = "unknown"
                if "/@" in href:
                    author = "@" + href.split("/@", 1)[1].split("/", 1)[0]
                text = str(card.get("text", ""))
                header_line = (text.splitlines()[0] if text else "")[:60]
                dt_raw = str(card.get("datetime", "")).strip()
                time_text = str(card.get("timeText", "")).strip()
                created_at = parse_social_timestamp(
                    dt_raw,
                    fallback_header=f"{time_text} {header_line}".strip(),
                )
                posts.append(
                    SocialPost(
                        platform=Platform.THREADS,
                        post_id=post_id,
                        post_url=href,
                        author=author,
                        text=text,
                        candidate_urls=list(card.get("links", [])),
                        source_context=label,
                        created_at=created_at,
                    )
                )
            logger.info("Threads Playwright [%s] -> %d post", label, len(posts))
            return posts
        finally:
            await page.close()

    def _build_threads_queries(self) -> list[str]:
        """Collapse redundant https:// and trailing-/ variants so Threads uses broad matching."""
        cleaned: list[str] = []
        seen: set[str] = set()
        for q in self.settings.search_queries:
            raw = q.strip()
            if not raw:
                continue
            if raw.startswith(("http://", "https://")) or ("/" in raw and "." in raw):
                norm = raw.removeprefix("https://").removeprefix("http://").removeprefix("www.").rstrip("/")
            else:
                norm = raw
            if norm and norm not in seen:
                seen.add(norm)
                cleaned.append(norm)
        return cleaned or ["claude.ai/referral"]

    async def _scrape_threads_live_tab(
        self, context: Any, query: str
    ) -> list[SocialPost]:
        """Keep persistent Threads Search tab open (on Recent) and reload fast."""
        target_url = f"https://www.threads.com/search?q={quote_plus(query)}&serp_type=recent"
        page = self._live_pages.get(query)
        is_first_load = page is None or page.is_closed()
        if is_first_load:
            page = await context.new_page()
            self._live_pages[query] = page

        try:
            if is_first_load:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                wait_ms = 9000
            else:
                await page.reload(wait_until="domcontentloaded", timeout=15000)
                wait_ms = 4000

            try:
                await page.wait_for_selector('a[href*="/post/"]', timeout=wait_ms)
            except Exception:
                pass

            if "/login" in page.url.lower():
                raise RuntimeError(
                    "Session Threads kedaluwarsa (redirect ke login). "
                    "Perbarui THREADS_SESSIONID atau THREADS_USERNAME/THREADS_PASSWORD di .env."
                )

            # Force refresh into Recent/Terbaru tab so cached Top results (16 posts) don't stick
            top_tab = page.get_by_role("tab", name=re.compile(r"^(Top|Populer|Teratas)$", re.I)).first
            recent_candidates = [
                page.get_by_role("tab", name=re.compile(r"^(Recent|Terbaru)$", re.I)).first,
                page.locator('a[href*="serp_type=recent"], a[href*="filter=recent"]').first,
                page.get_by_text("Recent", exact=True).first,
                page.get_by_text("Terbaru", exact=True).first,
            ]
            for tab_loc in recent_candidates:
                try:
                    if await tab_loc.count() > 0:
                        selected = await tab_loc.get_attribute("aria-selected")
                        if not is_first_load and await top_tab.count() > 0:
                            await top_tab.click(timeout=2000)
                            await page.wait_for_timeout(300)
                            await tab_loc.click(timeout=2500)
                            await page.wait_for_timeout(1600)
                        elif selected != "true":
                            await tab_loc.click(timeout=2500)
                            await page.wait_for_timeout(1600)
                        break
                except Exception:
                    continue

            # Scroll once so Threads mounts beyond the first 5-10 lazy-loaded cards
            try:
                await page.evaluate("window.scrollBy(0, 1400)")
                await page.wait_for_timeout(600)
            except Exception:
                await page.wait_for_timeout(500)
            cards = await page.eval_on_selector_all(
                'a[href*="/post/"]',
                """
                (anchors) => {
                    const seen = new Set();
                    const results = [];
                    for (const a of anchors) {
                        const href = (a.href || '').split('?')[0];
                        if (!href || seen.has(href)) continue;
                        seen.add(href);
                        const container = a.closest('div[data-pressable-container="true"]')
                            || a.closest('article')
                            || a.parentElement?.parentElement?.parentElement;
                        if (!container) continue;
                        const timeEl = container.querySelector('time')
                            || container.parentElement?.querySelector('time');
                        const links = Array.from(container.querySelectorAll('a[href]')).map(x => x.href);
                        results.push({
                            href,
                            text: container.innerText || '',
                            datetime: timeEl ? (timeEl.getAttribute('datetime') || '') : '',
                            timeText: timeEl ? (timeEl.innerText || timeEl.textContent || '') : '',
                            links
                        });
                        if (results.length >= 30) break;
                    }
                    return results;
                }
                """,
            )
            posts: list[SocialPost] = []
            for card in cards:
                href = str(card.get("href", "")).strip()
                if "/post/" not in href:
                    continue
                post_id = href.rstrip("/").rsplit("/", 1)[-1]
                author = "unknown"
                if "/@" in href:
                    author = "@" + href.split("/@", 1)[1].split("/", 1)[0]
                text = str(card.get("text", ""))
                header_line = (text.splitlines()[0] if text else "")[:60]
                dt_raw = str(card.get("datetime", "")).strip()
                time_text = str(card.get("timeText", "")).strip()
                created_at = parse_social_timestamp(
                    dt_raw,
                    fallback_header=f"{time_text} {header_line}".strip(),
                )
                posts.append(
                    SocialPost(
                        platform=Platform.THREADS,
                        post_id=post_id,
                        post_url=href,
                        author=author,
                        text=text,
                        candidate_urls=list(card.get("links", [])),
                        source_context=f"fast:{query}",
                        created_at=created_at,
                    )
                )
            newest_dt = max((p.created_at for p in posts if p.created_at), default=None)
            logger.info(
                "Threads FastTab [%s] -> %d post (terbaru=%s)",
                query,
                len(posts),
                newest_dt.isoformat() if newest_dt else "unknown",
            )
            return posts
        except Exception:
            try:
                if not page.is_closed():
                    await page.close()
            except Exception:
                pass
            self._live_pages.pop(query, None)
            raise

    async def _fetch_via_playwright(self) -> list[SocialPost]:
        now = time.monotonic()
        context = await self._ensure_playwright_context()
        collected: dict[str, SocialPost] = {}

        queries = self._build_threads_queries()
        if self.settings.fast_mode and queries:
            fast_queries = [q for q in queries if "/" in q or "." in q][:2] or queries[:2]
            query = fast_queries[self._query_cursor % len(fast_queries)]
            self._query_cursor = (self._query_cursor + 1) % len(fast_queries)
            for p in await self._scrape_threads_live_tab(context, query):
                collected[p.post_id] = p
        elif queries:
            query = queries[self._query_cursor % len(queries)]
            self._query_cursor = (self._query_cursor + 1) % len(queries)
            search_url = (
                f"https://www.threads.com/search?q={quote_plus(query)}&serp_type=recent"
            )
            for p in await self._scrape_threads_url(
                context, search_url, f"search:{query}", click_recent=True
            ):
                collected[p.post_id] = p

        run_secondary = (not self.settings.fast_mode) or (
            (now - self._last_secondary_mono) >= self.settings.secondary_scan_interval_seconds
        )
        if run_secondary:
            self._last_secondary_mono = now
            if self.settings.threads_scan_home:
                for p in await self._scrape_threads_url(
                    context, "https://www.threads.com/", "home", click_recent=False
                ):
                    collected[p.post_id] = p

            for handle in self.settings.threads_watch_profiles[:3]:
                for p in await self._scrape_threads_url(
                    context,
                    f"https://www.threads.com/@{handle}",
                    f"@{handle}",
                    click_recent=False,
                ):
                    collected[p.post_id] = p

        return list(collected.values())

    async def fetch_recent_posts(self) -> list[SocialPost]:
        ready, _ = self.status_summary()
        if not ready:
            return []

        if self.settings.threads_access_token:
            posts = await self._fetch_via_api()
        elif (
            self.settings.threads_storage_state_path.exists()
            or self.settings.threads_sessionid
            or (self.settings.threads_username and self.settings.threads_password)
        ) and not self._playwright_unavailable:
            try:
                posts = await self._fetch_via_playwright()
            except Exception as exc:
                msg = str(exc)
                if "Executable doesn't exist" in msg or "Host system is missing dependencies" in msg:
                    self._playwright_unavailable = True
                    logger.warning(
                        "Playwright Chromium tidak siap di panel/server ini (%s); "
                        "beralih ke Web Index Fallback.",
                        msg.splitlines()[0],
                    )
                    posts = (
                        await self._fallback.fetch(
                            self._get_client(), self.settings.search_queries
                        )
                        if self.settings.web_search_fallback
                        else []
                    )
                else:
                    raise
        elif self.settings.web_search_fallback:
            posts = await self._fallback.fetch(
                self._get_client(), self.settings.search_queries
            )
        else:
            return []

        if self.settings.resolve_short_urls and posts:
            await resolve_post_short_urls(posts, self._get_client())
        return posts

    async def close(self) -> None:
        for page in self._live_pages.values():
            try:
                if not page.is_closed():
                    await page.close()
            except Exception:
                pass
        self._live_pages.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._context is not None:
            await self._context.close()
            self._context = None
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
