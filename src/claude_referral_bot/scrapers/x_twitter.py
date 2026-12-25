from __future__ import annotations

import asyncio
import logging
import os
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote_plus

from ..config import Settings
from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost
from .base import BaseScraper, resolve_post_short_urls
from .session_pool import SessionPool
from .web_fallback import WebIndexFallback

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)


class XTwitterScraper(BaseScraper):
    platform = Platform.X

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._pw = None
        self._slot_browsers: dict[int, Any] = {}
        self._slot_contexts: dict[int, Any] = {}
        self._live_pages: dict[int, Any] = {}
        self._sessions = SessionPool(
            self._build_session_entries(),
            self.settings.x_proxies,
            cooldown_seconds=self.settings.session_cooldown_seconds,
        )
        self._live_graphql_posts: list[SocialPost] = []
        self._live_response_tasks: list[asyncio.Task[None]] = []
        self._live_statuses: list[int] = []
        self._live_doc_statuses: list[tuple[int, str]] = []
        self._last_secondary_mono: float = 0.0
        self._rate_limit_until: float = 0.0
        self._attempted_relogin: bool = False
        self._query_cursor: int = 0
        self._force_headed: bool = False
        self._playwright_unavailable: bool = False
        self._fallback = WebIndexFallback(Platform.X)

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.x_enabled:
            return False, "Dinonaktifkan di .env"
        if self.settings.x_bearer_token:
            return True, "Aktif (X API v2)"
        if self.settings.x_sessions and len(self._sessions) > 0:
            return True, f"Aktif (Playwright pool: {len(self._sessions)} sesi)"
        if self.settings.x_storage_state_path.exists():
            return True, f"Aktif (Playwright session: {self.settings.x_storage_state_path})"
        if self.settings.x_auth_token:
            return True, "Aktif (Playwright via X_AUTH_TOKEN cookie)"
        if self.settings.x_username and self.settings.x_password:
            return True, "Aktif (Playwright via X_USERNAME login)"
        if self.settings.x_nitter_base_url:
            return True, f"Aktif (Nitter RSS: {self.settings.x_nitter_base_url})"
        if self.settings.web_search_fallback:
            return (
                True,
                "Mode Fallback (Web Index — isi akun/cookie X di .env untuk live 30s)",
            )
        return (
            False,
            "Belum dikonfigurasi (isi X_AUTH_TOKEN, X_BEARER_TOKEN, atau jalankan save_auth_cookies.py x)",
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

    async def _fetch_via_api_v2(self) -> list[SocialPost]:
        client = self._get_client()
        query = "(" + " OR ".join(f'"{q}"' for q in self.settings.search_queries[:4]) + ") -is:retweet"
        resp = await client.get(
            "https://api.twitter.com/2/tweets/search/recent",
            headers={"Authorization": f"Bearer {self.settings.x_bearer_token}"},
            params={
                "query": query,
                "max_results": 25,
                "expansions": "author_id",
                "tweet.fields": "created_at,entities,author_id",
                "user.fields": "username",
            },
        )
        resp.raise_for_status()
        payload = resp.json()

        users = {
            u["id"]: u.get("username", "unknown")
            for u in payload.get("includes", {}).get("users", [])
        }
        posts: list[SocialPost] = []
        for tweet in payload.get("data", []):
            tweet_id = str(tweet.get("id", "")).strip()
            if not tweet_id:
                continue
            username = users.get(tweet.get("author_id"), "i")
            post_url = f"https://x.com/{username}/status/{tweet_id}"

            candidate_urls: list[str] = []
            for url_obj in tweet.get("entities", {}).get("urls", []):
                expanded = url_obj.get("expanded_url") or url_obj.get("unwound_url") or url_obj.get("url")
                if expanded:
                    candidate_urls.append(str(expanded))

            created_raw = tweet.get("created_at")
            created_at = (
                datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                if created_raw
                else None
            )
            posts.append(
                SocialPost(
                    platform=Platform.X,
                    post_id=tweet_id,
                    post_url=post_url,
                    author=f"@{username}",
                    text=str(tweet.get("text", "")),
                    candidate_urls=candidate_urls,
                    created_at=created_at,
                )
            )
        return posts

    async def _fetch_via_nitter_rss(self) -> list[SocialPost]:
        client = self._get_client()
        base = self.settings.x_nitter_base_url
        posts: list[SocialPost] = []
        queries = self.settings.search_queries
        if not queries:
            return []

        query = queries[self._query_cursor % len(queries)]
        self._query_cursor = (self._query_cursor + 1) % len(queries)

        resp = await client.get(f"{base}/search/rss", params={"f": "tweets", "q": query})
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        for item in root.findall("./channel/item"):
            title = item.findtext("title") or ""
            description = item.findtext("description") or ""
            link = (item.findtext("link") or "").strip()
            creator = (item.findtext("{http://purl.org/dc/elements/1.1/}creator") or "unknown").strip()
            if not link:
                continue
            # Convert nitter link back to x.com canonical URL
            x_link = link.replace(base, "https://x.com").split("#")[0]
            post_id = x_link.rstrip("/").rsplit("/", 1)[-1]
            posts.append(
                SocialPost(
                    platform=Platform.X,
                    post_id=post_id,
                    post_url=x_link,
                    author=creator,
                    text=f"{title}\n{description}".strip(),
                )
            )
        return posts

    DESKTOP_CHROME_UA = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    )

    def _build_session_entries(self) -> list[dict[str, Any]]:
        configured = list(self.settings.x_sessions or [])
        legacy = not configured
        raw_list = configured if configured else [{}]
        entries: list[dict[str, Any]] = []
        for idx, raw in enumerate(raw_list):
            if not isinstance(raw, dict):
                continue
            if legacy:
                auth_token = self.settings.x_auth_token
                ct0 = self.settings.x_ct0
                username = self.settings.x_username
                password = self.settings.x_password
                email = self.settings.x_email
                storage_path = self.settings.x_storage_state_path
            else:
                auth_token = raw.get("auth_token") or raw.get("x_auth_token")
                ct0 = raw.get("ct0") or raw.get("x_ct0")
                username = raw.get("username") or raw.get("x_username")
                password = raw.get("password") or raw.get("x_password")
                email = raw.get("email") or raw.get("x_email")
                path_raw = raw.get("storage_state_path") or raw.get("path")
                storage_path = (
                    Path(str(path_raw))
                    if path_raw
                    else Path(f"auth_states/x_session_{idx + 1}.json")
                )
            entries.append(
                {
                    "label": str(raw.get("label") or f"x-{idx + 1}"),
                    "auth_token": str(auth_token or "").strip() or None,
                    "ct0": str(ct0 or "").strip() or None,
                    "username": str(username or "").strip() or None,
                    "password": str(password or "").strip() or None,
                    "email": str(email or "").strip() or None,
                    "storage_state_path": Path(storage_path),
                }
            )
        return entries

    def _pool_ready(self) -> bool:
        if not self.settings.x_sessions:
            return bool(
                self.settings.x_storage_state_path.exists()
                or self.settings.x_auth_token
                or (self.settings.x_username and self.settings.x_password)
            )
        return any(
            slot.data.get("auth_token")
            or (slot.data.get("username") and slot.data.get("password"))
            or Path(slot.data.get("storage_state_path")).exists()
            for slot in self._sessions.slots
        )

    async def _launch_browser(self, pw: Any, slot: Any) -> Any:
        headless = False if self._force_headed else self.settings.playwright_headless
        args = ["--disable-blink-features=AutomationControlled"]
        if headless:
            args.append("--headless=new")
        proxy_opt: dict[str, Any] = {}
        if slot is not None and slot.proxy_config:
            proxy_opt["proxy"] = slot.proxy_config
        for channel in ("chrome", "chromium", None):
            try:
                kwargs: dict[str, Any] = {
                    "headless": headless,
                    "args": args,
                    **proxy_opt,
                }
                if channel is not None:
                    kwargs["channel"] = channel
                return await pw.chromium.launch(**kwargs)
            except Exception:
                continue
        return await pw.chromium.launch(headless=headless, args=args, **proxy_opt)

    async def _reset_playwright_browser(self, slot: Any = None) -> None:
        slots = [slot] if slot is not None else list(self._sessions.slots)
        for item in slots:
            idx = item.index
            page = self._live_pages.pop(idx, None)
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass
            ctx = self._slot_contexts.pop(idx, None)
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:
                    pass
            browser = self._slot_browsers.pop(idx, None)
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass
        if slot is None and self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None

    async def _ensure_playwright_context(self, slot: Any) -> Any:
        idx = slot.index
        if self._slot_contexts.get(idx) is not None:
            return self._slot_contexts[idx]
        if self._pw is None:
            from playwright.async_api import async_playwright

            self._pw = await async_playwright().start()
        browser = await self._launch_browser(self._pw, slot)
        storage_path = Path(slot.data.get("storage_state_path"))
        has_state = storage_path.exists()
        if has_state:
            context = await browser.new_context(
                storage_state=str(storage_path),
                viewport={"width": 1280, "height": 900},
                locale="en-US",
                user_agent=self.DESKTOP_CHROME_UA,
            )
        else:
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900},
                locale="en-US",
                user_agent=self.DESKTOP_CHROME_UA,
            )
            await context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            auth_token = slot.data.get("auth_token")
            ct0 = slot.data.get("ct0")
            if auth_token:
                cookies: list[dict[str, Any]] = []
                for domain in (".x.com", ".twitter.com"):
                    cookies.append(
                        {
                            "name": "auth_token",
                            "value": auth_token,
                            "domain": domain,
                            "path": "/",
                            "httpOnly": True,
                            "secure": True,
                            "sameSite": "None",
                        }
                    )
                    if ct0:
                        cookies.append(
                            {
                                "name": "ct0",
                                "value": ct0,
                                "domain": domain,
                                "path": "/",
                                "secure": True,
                                "sameSite": "Lax",
                            }
                        )
                await context.add_cookies(cookies)
                if not ct0:
                    warmup_page = await context.new_page()
                    try:
                        await warmup_page.goto(
                            "https://x.com/home",
                            wait_until="domcontentloaded",
                            timeout=15000,
                        )
                        await warmup_page.wait_for_timeout(1500)
                    except Exception:
                        pass
                    finally:
                        await warmup_page.close()
            elif slot.data.get("username") and slot.data.get("password"):
                await self._login_with_credentials(context, slot)
        self._slot_browsers[idx] = browser
        self._slot_contexts[idx] = context
        return context

    async def _login_with_credentials(self, context: Any, slot: Any = None) -> None:
        """Attempt standard X form login using credentials; stop if CAPTCHA/2FA appears."""
        data = slot.data if slot is not None else {}
        username = data.get("username") or self.settings.x_username or ""
        password = data.get("password") or self.settings.x_password or ""
        email = data.get("email") or self.settings.x_email or username
        storage_path = Path(
            data.get("storage_state_path") or self.settings.x_storage_state_path
        )
        page = await context.new_page()
        try:
            await page.goto(
                "https://x.com/i/flow/login",
                wait_until="domcontentloaded",
                timeout=25000,
            )
            user_input = page.locator('input[autocomplete="username"]')
            await user_input.wait_for(timeout=15000)
            await user_input.fill(username)
            await user_input.press("Enter")
            await page.wait_for_timeout(2000)

            body_l = (await page.inner_text("body")).lower()
            if "captcha" in body_l or await page.locator('iframe[src*="arkose"]').count() > 0:
                raise RuntimeError(
                    "Login X memunculkan CAPTCHA/verifikasi manusia. "
                    "Silakan isi cookie X_AUTH_TOKEN & X_CT0 di .env."
                )

            alt_input = page.locator('input[data-testid="ocfEnterTextTextInput"]')
            if await alt_input.count() > 0:
                await alt_input.fill(email or username)
                await alt_input.press("Enter")
                await page.wait_for_timeout(2000)

            pwd_input = page.locator('input[name="password"]')
            await pwd_input.wait_for(timeout=12000)
            await pwd_input.fill(password)
            await pwd_input.press("Enter")
            await page.wait_for_timeout(4000)

            body_after = (await page.inner_text("body")).lower()
            if any(
                kw in body_after
                for kw in ("verification code", "two-factor", "captcha", "confirm your email")
            ):
                raise RuntimeError(
                    "Login X meminta verifikasi 2FA/email/CAPTCHA. "
                    "Gunakan X_AUTH_TOKEN & X_CT0 di .env."
                )

            if "/login" in page.url.lower():
                raise RuntimeError(
                    "Login X gagal (masih di halaman login). Periksa X_USERNAME/X_PASSWORD atau gunakan cookie X_AUTH_TOKEN & X_CT0."
                )

            storage_path.parent.mkdir(parents=True, exist_ok=True)
            await context.storage_state(path=str(storage_path))
            logger.info("Login X berhasil dan session disimpan ke %s", storage_path)
        finally:
            await page.close()

    async def _scrape_x_url(
        self, context: Any, target_url: str, label: str
    ) -> list[SocialPost]:
        page = await context.new_page()
        graphql_posts: list[SocialPost] = []
        response_tasks: list[asyncio.Task[None]] = []
        api_statuses: list[int] = []
        doc_statuses: list[tuple[int, str]] = []

        async def _capture_json(response: Any) -> None:
            try:
                data = await response.json()
                graphql_posts.extend(self._extract_from_graphql(data))
            except Exception:
                return

        def handle_response(response: Any) -> None:
            try:
                if response.request.is_navigation_request():
                    doc_statuses.append((int(response.status), response.url))
            except Exception:
                pass
            if any(
                op in response.url
                for op in ("SearchTimeline", "HomeTimeline", "HomeLatestTimeline", "UserTweets")
            ):
                api_statuses.append(int(response.status))
                if response.status == 200:
                    response_tasks.append(asyncio.create_task(_capture_json(response)))

        page.on("response", handle_response)
        try:
            try:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            except Exception as nav_exc:
                if "ERR_HTTP_RESPONSE_CODE_FAILURE" in str(nav_exc):
                    logger.warning(
                        "X [%s] gagal navigasi (ERR_HTTP_RESPONSE_CODE_FAILURE, doc_statuses=%s). "
                        "Jika HTTP 403/429 terus terjadi di headless, coba PLAYWRIGHT_HEADLESS=false atau perbarui cookie X.",
                        label,
                        doc_statuses,
                    )
                    return []
                raise

            try:
                await page.wait_for_selector(
                    'article, [data-testid="emptyState"], input[name="text"]',
                    timeout=12000,
                )
            except Exception:
                pass

            await page.wait_for_timeout(1500)
            if response_tasks:
                await asyncio.gather(*response_tasks, return_exceptions=True)

            current_url = page.url.lower()
            if "/login" in current_url or "/i/flow/login" in current_url or "/account/access" in current_url:
                raise RuntimeError(
                    "Session X ditolak atau perlu verifikasi ulang (redirect ke login). "
                    "Perbarui cookie X_AUTH_TOKEN & X_CT0 atau cek X_USERNAME/X_PASSWORD di .env."
                )

            if graphql_posts:
                deduped = {p.post_id: p for p in graphql_posts}
                logger.info(
                    "X Playwright [%s] -> %d tweet (GraphQL, statuses=%s)",
                    label,
                    len(deduped),
                    api_statuses,
                )
                return list(deduped.values())

            articles = await page.eval_on_selector_all(
                'article',
                """
                (els) => els.slice(0, 25).map(el => {
                    const textEl = el.querySelector('[data-testid="tweetText"]');
                    const timeEl = el.querySelector('time');
                    const timeLink = el.querySelector('a[href*="/status/"]');
                    const links = Array.from(el.querySelectorAll('a[href]')).map(a => a.href);
                    return {
                        text: textEl ? textEl.innerText : el.innerText,
                        href: timeLink ? timeLink.href : '',
                        datetime: timeEl ? timeEl.getAttribute('datetime') : '',
                        links
                    };
                })
                """,
            )
            dom_posts: list[SocialPost] = []
            for item in articles:
                href = str(item.get("href", "")).split("?")[0]
                if "/status/" not in href:
                    continue
                parts = href.split("/status/")
                post_id = parts[-1].split("/")[0]
                author = "@" + parts[0].rstrip("/").rsplit("/", 1)[-1]
                dt_raw = str(item.get("datetime", "")).strip()
                text_val = str(item.get("text", ""))
                created_at = parse_social_timestamp(
                    dt_raw, fallback_header=(text_val.splitlines()[0] if text_val else "")[:60]
                )
                dom_posts.append(
                    SocialPost(
                        platform=Platform.X,
                        post_id=post_id,
                        post_url=href,
                        author=author,
                        text=text_val,
                        candidate_urls=list(item.get("links", [])),
                        source_context=label,
                        created_at=created_at,
                    )
                )

            if not dom_posts:
                try:
                    body_text = " ".join((await page.inner_text("body")).split())[:220]
                except Exception:
                    body_text = ""
                logger.warning(
                    "X Playwright [%s] -> 0 tweet (statuses=%s, url=%s, text=%r)",
                    label,
                    api_statuses,
                    page.url,
                    body_text,
                )
                lower_body = body_text.lower()
                if any(st in {401, 403} for st in api_statuses) or any(
                    kw in lower_body
                    for kw in ("sign in to x", "log in", "something went wrong", "rate limit")
                ):
                    raise RuntimeError(
                        f"X menolak sesi / gagal memuat hasil (statuses={api_statuses}, info={body_text[:100]!r}). "
                        "Perbarui X_AUTH_TOKEN & X_CT0 atau cek X_USERNAME/X_PASSWORD di .env."
                    )
            else:
                logger.info("X Playwright [%s] -> %d tweet (DOM)", label, len(dom_posts))
            return dom_posts
        finally:
            await page.close()

    def _build_fast_query(self) -> str:
        """Build a clean X Search query matching referral URLs directly."""
        queries = self.settings.search_queries
        if not queries:
            return "claude.ai/referral"

        terms: list[str] = []
        seen: set[str] = set()
        for q in queries[:3]:
            stripped = q.strip()
            if not stripped:
                continue
            if stripped.startswith(("http://", "https://")) or ("/" in stripped and "." in stripped):
                host_path = (
                    stripped.rstrip("/")
                    .removeprefix("https://")
                    .removeprefix("http://")
                    .removeprefix("www.")
                )
                if host_path and host_path not in seen:
                    seen.add(host_path)
                    terms.append(host_path)
            elif stripped not in seen:
                seen.add(stripped)
                terms.append(stripped)

        if not terms:
            return "claude.ai/referral"
        if len(terms) == 1:
            return terms[0]
        return " OR ".join(terms[:4])

    async def _navigate_x_search_via_spa(
        self, page: Any, query: str
    ) -> bool:
        """Open x.com/home and drive the Search box via SPA to bypass SSR /search blocks."""
        try:
            if "x.com" not in page.url:
                await page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=20000)
                await page.wait_for_timeout(1500)
            search_box = page.locator('input[data-testid="SearchBox_Search_Input"]').first
            await search_box.wait_for(timeout=8000)
            await search_box.click()
            await search_box.fill(query)
            await search_box.press("Enter")
            await page.wait_for_timeout(1500)
            latest_tab = page.locator(
                '[role="tab"]:has-text("Latest"), [role="tab"]:has-text("Terbaru"), a[href*="f=live"]'
            ).first
            if await latest_tab.count() > 0:
                await latest_tab.click(timeout=3000)
            return True
        except Exception as exc:
            logger.debug("X SPA search navigation fallback failed: %s", exc)
            return False

    async def _refresh_x_search_spa(self, page: Any, query: str) -> bool:
        """Trigger a fresh SearchTimeline XHR via SPA tab/input without SSR page.reload."""
        try:
            top_tab = page.locator('[role="tab"]:has-text("Top"), [role="tab"]:has-text("Populer")').first
            latest_tab = page.locator(
                '[role="tab"]:has-text("Latest"), [role="tab"]:has-text("Terbaru"), a[href*="f=live"]'
            ).first
            if await latest_tab.count() > 0:
                if await top_tab.count() > 0:
                    await top_tab.click(timeout=2000)
                    await page.wait_for_timeout(250)
                await latest_tab.click(timeout=2500)
                return True

            search_box = page.locator('input[data-testid="SearchBox_Search_Input"]').first
            if await search_box.count() > 0:
                await search_box.click()
                await search_box.fill(query)
                await search_box.press("Enter")
                return True
        except Exception:
            pass
        return False

    async def _scrape_x_live_tab(
        self, context: Any, target_url: str, label: str, raw_query: str, slot: Any
    ) -> list[SocialPost]:
        """Keep one X Search tab open per session and refresh cleanly for sub-10s capture."""
        slot_key = slot.index
        existing_page = self._live_pages.get(slot_key)
        is_first_load = existing_page is None or existing_page.is_closed()
        if is_first_load:
            existing_page = await context.new_page()
            self._live_pages[slot_key] = existing_page

            async def _capture_json(response: Any) -> None:
                try:
                    data = await response.json()
                    self._live_graphql_posts.extend(self._extract_from_graphql(data))
                except Exception:
                    return

            def handle_response(response: Any) -> None:
                try:
                    if response.request.is_navigation_request():
                        self._live_doc_statuses.append((int(response.status), response.url))
                except Exception:
                    pass
                if "SearchTimeline" in response.url:
                    self._live_statuses.append(int(response.status))
                    if response.status == 200:
                        self._live_response_tasks.append(
                            asyncio.create_task(_capture_json(response))
                        )

            existing_page.on("response", handle_response)

        page = existing_page
        self._live_graphql_posts.clear()
        self._live_response_tasks.clear()
        self._live_statuses.clear()
        self._live_doc_statuses.clear()

        try:
            if is_first_load or "/search" not in page.url:
                try:
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                except Exception as nav_exc:
                    if "ERR_HTTP_RESPONSE_CODE_FAILURE" in str(nav_exc):
                        logger.warning(
                            "X /search SSR diblokir (ERR_HTTP_RESPONSE_CODE_FAILURE, doc_statuses=%s); mencoba SPA lewat x.com/home...",
                            self._live_doc_statuses,
                        )
                        spa_ok = await self._navigate_x_search_via_spa(page, raw_query)
                        if not spa_ok:
                            self._rate_limit_until = time.monotonic() + 60
                            raise RuntimeError(
                                f"X menolak akses /search (ERR_HTTP_RESPONSE_CODE_FAILURE, doc_statuses={self._live_doc_statuses}). "
                                "Cooldown 60s & pakai fallback."
                            ) from nav_exc
                    else:
                        raise
                wait_sel_ms = 10000
            else:
                refreshed = await self._refresh_x_search_spa(page, raw_query)
                if not refreshed:
                    try:
                        await page.reload(wait_until="domcontentloaded", timeout=15000)
                    except Exception as reload_exc:
                        if "ERR_HTTP_RESPONSE_CODE_FAILURE" in str(reload_exc):
                            self._rate_limit_until = time.monotonic() + 60
                            raise RuntimeError(
                                "X rate-limit/blokir saat reload /search (ERR_HTTP_RESPONSE_CODE_FAILURE). Cooldown 60s."
                            ) from reload_exc
                        raise
                wait_sel_ms = 4500

            try:
                await page.wait_for_selector(
                    'article, [data-testid="emptyState"], input[name="text"]',
                    timeout=wait_sel_ms,
                )
            except Exception:
                pass

            await page.wait_for_timeout(900)
            if self._live_response_tasks:
                await asyncio.gather(*self._live_response_tasks, return_exceptions=True)

            if any(st == 429 for st in self._live_statuses):
                self._rate_limit_until = time.monotonic() + 60
                logger.warning("X Search rate-limited (429); jeda otomatis 60 detik.")
                return []

            current_url = page.url.lower()
            if "/login" in current_url or "/i/flow/login" in current_url or "/account/access" in current_url:
                if (
                    not self._attempted_relogin
                    and self.settings.x_username
                    and self.settings.x_password
                ):
                    self._attempted_relogin = True
                    logger.warning("Cookie X dialihkan ke login; mencoba login ulang via X_USERNAME...")
                    await context.clear_cookies()
                    await self._login_with_credentials(context)
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                    await page.wait_for_timeout(1500)
                    if self._live_response_tasks:
                        await asyncio.gather(*self._live_response_tasks, return_exceptions=True)
                else:
                    raise RuntimeError(
                        "Session X ditolak atau perlu verifikasi ulang (redirect ke login). "
                        "Perbarui cookie X_AUTH_TOKEN & X_CT0 atau cek X_USERNAME/X_PASSWORD di .env."
                    )

            # Extract DOM cards too so card.wrapper t.co links are always captured even if GraphQL omitted them
            articles = await page.eval_on_selector_all(
                'article',
                r"""
                (els) => els.slice(0, 20).map(el => {
                    const textEl = el.querySelector('[data-testid="tweetText"]');
                    const timeEl = el.querySelector('time');
                    const anchors = Array.from(el.querySelectorAll('a[href*="/status/"]'));
                    const timeLink = anchors.find(a => /\/status\/\d+/.test(a.href)) || anchors[0];
                    const links = Array.from(el.querySelectorAll('a[href]')).map(a => a.href);
                    let text = textEl ? textEl.innerText : '';
                    if (!text) {
                        const lines = String(el.innerText || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean);
                        text = lines.slice(3).join('\n') || lines.join('\n');
                    }
                    return {
                        text,
                        href: timeLink ? timeLink.href : '',
                        datetime: timeEl ? timeEl.getAttribute('datetime') : '',
                        timeText: timeLink ? (timeLink.innerText || '').trim() : '',
                        links
                    };
                })
                """,
            )
            if not self._live_graphql_posts and not articles:
                # If Latest/f=live shows emptyState, check Top tab on the same page
                top_tab = page.locator('[role="tab"]:has-text("Top"), [role="tab"]:has-text("Populer")').first
                if await top_tab.count() > 0:
                    try:
                        await top_tab.click(timeout=2000)
                        await page.wait_for_timeout(1800)
                        if self._live_response_tasks:
                            await asyncio.gather(*self._live_response_tasks, return_exceptions=True)
                        articles = await page.eval_on_selector_all(
                            'article',
                            r"""
                            (els) => els.slice(0, 20).map(el => {
                                const textEl = el.querySelector('[data-testid="tweetText"]');
                                const timeEl = el.querySelector('time');
                                const anchors = Array.from(el.querySelectorAll('a[href*="/status/"]'));
                                const timeLink = anchors.find(a => /\/status\/\d+/.test(a.href)) || anchors[0];
                                const links = Array.from(el.querySelectorAll('a[href]')).map(a => a.href);
                                let text = textEl ? textEl.innerText : '';
                                if (!text) {
                                    const lines = String(el.innerText || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean);
                                    text = lines.slice(3).join('\n') || lines.join('\n');
                                }
                                return {
                                    text,
                                    href: timeLink ? timeLink.href : '',
                                    datetime: timeEl ? timeEl.getAttribute('datetime') : '',
                                    timeText: timeLink ? (timeLink.innerText || '').trim() : '',
                                    links
                                };
                            })
                            """,
                        )
                    except Exception:
                        pass

            dom_links_by_id: dict[str, list[str]] = {}
            for item in articles:
                href = str(item.get("href", "")).split("?")[0]
                if "/status/" in href:
                    pid = href.split("/status/")[-1].split("/")[0]
                    dom_links_by_id[pid] = list(item.get("links", []))

            if self._live_graphql_posts:
                deduped = {p.post_id: p for p in self._live_graphql_posts}
                for pid, post_obj in deduped.items():
                    for d_url in dom_links_by_id.get(pid, []):
                        if d_url not in post_obj.candidate_urls:
                            post_obj.candidate_urls.append(d_url)
                logger.info(
                    "X FastTab [%s] -> %d tweet (GraphQL)",
                    label,
                    len(deduped),
                )
                return list(deduped.values())
            dom_posts: list[SocialPost] = []
            for item in articles:
                href = str(item.get("href", "")).split("?")[0]
                if "/status/" not in href:
                    continue
                parts = href.split("/status/")
                post_id = parts[-1].split("/")[0]
                author = "@" + parts[0].rstrip("/").rsplit("/", 1)[-1]
                dt_raw = str(item.get("datetime", "") or item.get("timeText", "")).strip()
                text_val = str(item.get("text", ""))
                created_at = parse_social_timestamp(
                    dt_raw,
                    fallback_header=(text_val.splitlines()[0] if text_val else "")[:60],
                )
                dom_posts.append(
                    SocialPost(
                        platform=Platform.X,
                        post_id=post_id,
                        post_url=href,
                        author=author,
                        text=text_val,
                        candidate_urls=list(item.get("links", [])),
                        source_context=label,
                        created_at=created_at,
                    )
                )
            if dom_posts:
                logger.info("X FastTab [%s] -> %d tweet (DOM)", label, len(dom_posts))
            else:
                try:
                    body_text = " ".join((await page.inner_text("body")).split())[:180]
                except Exception:
                    body_text = ""
                logger.warning(
                    "X FastTab [%s] -> 0 tweet (statuses=%s, url=%s, text=%r)",
                    label,
                    self._live_statuses,
                    page.url,
                    body_text,
                )
            return dom_posts
        except Exception:
            # Reset persistent tab if crashed/closed so next tick creates a fresh one
            try:
                current_page = self._live_pages.pop(slot_key, None)
                if current_page is not None and not current_page.is_closed():
                    await current_page.close()
            except Exception:
                pass
            raise

    async def _fetch_via_playwright(self) -> list[SocialPost]:
        now = time.monotonic()
        if now < self._rate_limit_until:
            return []

        collected: dict[str, SocialPost] = {}
        active_slot = None
        active_context = None
        last_err: Exception | None = None
        attempted_any = False

        for _ in range(max(1, len(self._sessions))):
            slot = self._sessions.acquire()
            if slot is None:
                break
            attempted_any = True
            try:
                context = await self._ensure_playwright_context(slot)
            except Exception as exc:
                self._sessions.mark_failure(slot, f"browser launch: {exc}")
                last_err = exc
                continue

            slot_posts: dict[str, SocialPost] = {}
            slot_err: Exception | None = None
            if self.settings.fast_mode:
                fast_query = self._build_fast_query()
                search_url = (
                    f"https://x.com/search?q={quote_plus(fast_query)}&src=typed_query&f=live"
                )
                try:
                    for p in await self._scrape_x_live_tab(
                        context, search_url, f"fast:{fast_query}", fast_query, slot
                    ):
                        slot_posts[p.post_id] = p
                except Exception as exc:
                    slot_err = exc

                has_display = bool(
                    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                )
                if (
                    not slot_posts
                    and not self._force_headed
                    and self.settings.playwright_headless
                    and has_display
                ):
                    logger.warning(
                        "X headless mengembalikan 0 tweet / ditolak; beralih otomatis ke Chromium desktop non-headless..."
                    )
                    self._force_headed = True
                    self._rate_limit_until = 0.0
                    await self._reset_playwright_browser(slot)
                    try:
                        context = await self._ensure_playwright_context(slot)
                        for p in await self._scrape_x_live_tab(
                            context, search_url, f"fast:{fast_query}", fast_query, slot
                        ):
                            slot_posts[p.post_id] = p
                        slot_err = None
                    except Exception as headed_exc:
                        slot_err = headed_exc
            elif self.settings.search_queries:
                queries = self.settings.search_queries
                query = queries[self._query_cursor % len(queries)]
                self._query_cursor = (self._query_cursor + 1) % len(queries)
                search_url = (
                    f"https://x.com/search?q={quote_plus(query)}&src=typed_query&f=live"
                )
                try:
                    for p in await self._scrape_x_url(context, search_url, f"search:{query}"):
                        slot_posts[p.post_id] = p
                except Exception as exc:
                    slot_err = exc

            if slot_posts:
                collected.update(slot_posts)
                self._sessions.mark_success(slot)
                active_slot = slot
                active_context = context
                break

            if slot_err is not None:
                reason = str(slot_err)
                lower = reason.lower()
                cooldown = (
                    600
                    if any(
                        kw in lower
                        for kw in ("429", "rate limit", "rate-limit", "login", "captcha", "blocked")
                    )
                    else None
                )
                self._sessions.mark_failure(slot, reason, cooldown)
                last_err = slot_err
            else:
                self._sessions.record_empty(slot, "0 tweet", threshold=2)
                logger.warning("X sesi %s mengembalikan 0 tweet.", slot.label)

        if active_context is not None:
            run_secondary = (
                time.monotonic() >= self._rate_limit_until
                and (
                    (not self.settings.fast_mode)
                    or (
                        (now - self._last_secondary_mono)
                        >= self.settings.secondary_scan_interval_seconds
                    )
                )
            )
            if run_secondary:
                self._last_secondary_mono = now
                if self.settings.x_scan_home:
                    try:
                        for p in await self._scrape_x_url(
                            active_context, "https://x.com/home", "home"
                        ):
                            collected[p.post_id] = p
                    except Exception as exc:
                        logger.warning("X Home scan skipped: %s", exc)

                for handle in self.settings.x_watch_profiles[:3]:
                    try:
                        for p in await self._scrape_x_url(
                            active_context, f"https://x.com/{handle}", f"@{handle}"
                        ):
                            collected[p.post_id] = p
                    except Exception as exc:
                        logger.warning("X profile @%s scan skipped: %s", handle, exc)
        elif not collected:
            if not attempted_any:
                if self._sessions.all_cooling():
                    logger.info(
                        "X: semua sesi sedang cooldown (%s); scan dilewati.",
                        self._sessions.status_summary(),
                    )
                return []
            if self.settings.web_search_fallback:
                err_text = str(last_err) if last_err is not None else "0 tweet"
                logger.warning(
                    "X Playwright gagal (%s); beralih ke Web Index Fallback.", err_text
                )
                for p in await self._fallback.fetch(
                    self._get_client(), self.settings.search_queries
                ):
                    collected[p.post_id] = p
            elif last_err is not None:
                raise last_err
            elif self.settings.fast_mode:
                raise RuntimeError("X Playwright mengembalikan 0 tweet tanpa fallback")

        return list(collected.values())

    @staticmethod
    def _extract_from_graphql(data: Any) -> list[SocialPost]:
        """Recursively scan X SearchTimeline GraphQL JSON for tweet results."""
        found: list[SocialPost] = []
        seen_ids: set[str] = set()

        def parse_tweet_node(tweet_node: dict[str, Any]) -> None:
            legacy = tweet_node.get("legacy") or {}
            tweet_id = str(legacy.get("id_str") or tweet_node.get("rest_id") or "").strip()
            if not tweet_id or tweet_id in seen_ids:
                return
            user_result = (
                tweet_node.get("core", {})
                .get("user_results", {})
                .get("result", {})
            )
            screen_name = str(
                user_result.get("core", {}).get("screen_name")
                or user_result.get("legacy", {}).get("screen_name")
                or "i"
            )
            note_text = (
                tweet_node.get("note_tweet", {})
                .get("note_tweet_results", {})
                .get("result", {})
                .get("text")
            )
            full_text = str(note_text or legacy.get("full_text") or "")
            urls = [
                u.get("expanded_url") or u.get("url")
                for u in legacy.get("entities", {}).get("urls", [])
                if u.get("expanded_url") or u.get("url")
            ]
            # Also extract URLs from X link preview cards (e.g., "Join Claude!" card without text URL)
            card = tweet_node.get("card") or {}
            if isinstance(card, dict):
                for key in ("rest_id", "url"):
                    val = card.get(key)
                    if isinstance(val, str) and val.startswith(("http://", "https://")):
                        urls.append(val)
                card_legacy = card.get("legacy") or {}
                if isinstance(card_legacy, dict):
                    card_url = card_legacy.get("url")
                    if isinstance(card_url, str) and card_url.startswith(("http://", "https://")):
                        urls.append(card_url)
                    bvals = card_legacy.get("binding_values") or []
                    if isinstance(bvals, list):
                        for item in bvals:
                            if not isinstance(item, dict):
                                continue
                            sval = (item.get("value") or {}).get("string_value")
                            if isinstance(sval, str) and sval.startswith(("http://", "https://")):
                                urls.append(sval)
                    elif isinstance(bvals, dict):
                        for item in bvals.values():
                            if not isinstance(item, dict):
                                continue
                            sval = item.get("string_value")
                            if isinstance(sval, str) and sval.startswith(("http://", "https://")):
                                urls.append(sval)

            seen_ids.add(tweet_id)
            created_raw = legacy.get("created_at")
            created_at = datetime.now(timezone.utc)
            if isinstance(created_raw, str) and created_raw.strip():
                try:
                    created_at = parsedate_to_datetime(created_raw).astimezone(timezone.utc)
                except Exception:
                    pass
            found.append(
                SocialPost(
                    platform=Platform.X,
                    post_id=tweet_id,
                    post_url=f"https://x.com/{screen_name}/status/{tweet_id}",
                    author=f"@{screen_name}",
                    text=full_text,
                    candidate_urls=[str(u) for u in urls if u],
                    created_at=created_at,
                )
            )

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                typename = node.get("__typename")
                if typename == "Tweet" and "legacy" in node:
                    parse_tweet_node(node)
                elif typename == "TweetWithVisibilityResults" and isinstance(
                    node.get("tweet"), dict
                ):
                    parse_tweet_node(node["tweet"])
                for val in node.values():
                    walk(val)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(data)
        return found

    async def fetch_recent_posts(self) -> list[SocialPost]:
        ready, _ = self.status_summary()
        if not ready:
            return []

        if self.settings.x_bearer_token:
            posts = await self._fetch_via_api_v2()
        elif self._pool_ready() and not self._playwright_unavailable:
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
        elif self.settings.x_nitter_base_url:
            posts = await self._fetch_via_nitter_rss()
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
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        await self._reset_playwright_browser()
