from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from datetime import datetime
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


class ThreadsScraper(BaseScraper):
    platform = Platform.THREADS

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._pw = None
        self._slot_browsers: dict[int, Any] = {}
        self._slot_contexts: dict[int, Any] = {}
        self._live_pages: dict[tuple[int, str], Any] = {}
        self._sessions = SessionPool(
            self._build_session_entries(),
            self.settings.threads_proxies,
            cooldown_seconds=self.settings.session_cooldown_seconds,
        )
        self._last_secondary_mono: float = 0.0
        self._query_cursor: int = 0
        self._playwright_unavailable: bool = False
        self._fallback = WebIndexFallback(Platform.THREADS)

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.threads_enabled:
            return False, "Dinonaktifkan di .env"
        if self.settings.threads_access_token:
            return True, "Aktif (Threads Graph API)"
        if self.settings.threads_sessions and len(self._sessions) > 0:
            return True, f"Aktif (Playwright pool: {len(self._sessions)} sesi)"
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

    def _build_session_entries(self) -> list[dict[str, Any]]:
        configured = list(self.settings.threads_sessions or [])
        legacy = not configured
        raw_list = configured if configured else [{}]
        entries: list[dict[str, Any]] = []
        for idx, raw in enumerate(raw_list):
            if not isinstance(raw, dict):
                continue
            if legacy:
                sessionid = self.settings.threads_sessionid
                csrftoken = self.settings.threads_csrftoken
                ds_user_id = self.settings.threads_ds_user_id
                username = self.settings.threads_username
                password = self.settings.threads_password
                storage_path = self.settings.threads_storage_state_path
            else:
                sessionid = raw.get("sessionid") or raw.get("threads_sessionid")
                csrftoken = raw.get("csrftoken") or raw.get("threads_csrftoken")
                ds_user_id = raw.get("ds_user_id") or raw.get("threads_ds_user_id")
                username = raw.get("username") or raw.get("threads_username")
                password = raw.get("password") or raw.get("threads_password")
                path_raw = raw.get("storage_state_path") or raw.get("path")
                storage_path = (
                    Path(str(path_raw))
                    if path_raw
                    else Path(f"auth_states/threads_session_{idx + 1}.json")
                )
            entries.append(
                {
                    "label": str(raw.get("label") or f"threads-{idx + 1}"),
                    "sessionid": str(sessionid or "").strip() or None,
                    "csrftoken": str(csrftoken or "").strip() or None,
                    "ds_user_id": str(ds_user_id or "").strip() or None,
                    "username": str(username or "").strip() or None,
                    "password": str(password or "").strip() or None,
                    "storage_state_path": Path(storage_path),
                }
            )
        return entries

    def _pool_ready(self) -> bool:
        if not self.settings.threads_sessions:
            return bool(
                self.settings.threads_storage_state_path.exists()
                or self.settings.threads_sessionid
                or (self.settings.threads_username and self.settings.threads_password)
            )
        return any(
            slot.data.get("sessionid")
            or (slot.data.get("username") and slot.data.get("password"))
            or Path(slot.data.get("storage_state_path")).exists()
            for slot in self._sessions.slots
        )

    async def _launch_browser(self, pw: Any, slot: Any) -> Any:
        args = ["--disable-blink-features=AutomationControlled"]
        if self.settings.playwright_headless:
            args.append("--headless=new")
        proxy_opt: dict[str, Any] = {}
        if slot is not None and slot.proxy_config:
            proxy_opt["proxy"] = slot.proxy_config
        for channel in ("chrome", "chromium", None):
            try:
                kwargs: dict[str, Any] = {
                    "headless": self.settings.playwright_headless,
                    "args": args,
                    **proxy_opt,
                }
                if channel is not None:
                    kwargs["channel"] = channel
                return await pw.chromium.launch(**kwargs)
            except Exception:
                continue
        return await pw.chromium.launch(
            headless=self.settings.playwright_headless, args=args, **proxy_opt
        )

    async def _reset_playwright_browser(self, slot: Any = None) -> None:
        slots = [slot] if slot is not None else list(self._sessions.slots)
        for item in slots:
            idx = item.index
            for key in [k for k in list(self._live_pages) if k[0] == idx]:
                page = self._live_pages.pop(key, None)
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
        from playwright.async_api import async_playwright

        if self._pw is None:
            self._pw = await async_playwright().start()
        browser = await self._launch_browser(self._pw, slot)
        storage_path = Path(slot.data.get("storage_state_path"))
        has_state = storage_path.exists()
        if has_state:
            context = await browser.new_context(
                storage_state=str(storage_path),
                viewport={"width": 1280, "height": 900},
                user_agent=self.DESKTOP_CHROME_UA,
            )
        else:
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900},
                user_agent=self.DESKTOP_CHROME_UA,
            )
            await context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            sessionid = slot.data.get("sessionid")
            if sessionid:
                cookies: list[dict[str, Any]] = []
                for domain in (".threads.com", ".threads.net"):
                    cookies.append(
                        {
                            "name": "sessionid",
                            "value": sessionid,
                            "domain": domain,
                            "path": "/",
                            "httpOnly": True,
                            "secure": True,
                            "sameSite": "None",
                        }
                    )
                    if slot.data.get("csrftoken"):
                        cookies.append(
                            {
                                "name": "csrftoken",
                                "value": slot.data["csrftoken"],
                                "domain": domain,
                                "path": "/",
                                "secure": True,
                                "sameSite": "Lax",
                            }
                        )
                    if slot.data.get("ds_user_id"):
                        cookies.append(
                            {
                                "name": "ds_user_id",
                                "value": slot.data["ds_user_id"],
                                "domain": domain,
                                "path": "/",
                                "secure": True,
                                "sameSite": "Lax",
                            }
                        )
                await context.add_cookies(cookies)
            elif slot.data.get("username") and slot.data.get("password"):
                await self._login_with_credentials(context, slot)
        self._slot_browsers[idx] = browser
        self._slot_contexts[idx] = context
        return context

    async def _login_with_credentials(self, context: Any, slot: Any = None) -> None:
        """Attempt standard Threads/Instagram form login; stop if 2FA/CAPTCHA appears."""
        data = slot.data if slot is not None else {}
        username = data.get("username") or self.settings.threads_username or ""
        password = data.get("password") or self.settings.threads_password or ""
        storage_path = Path(
            data.get("storage_state_path") or self.settings.threads_storage_state_path
        )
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
            await user_input.fill(username)

            pwd_input = page.locator('input[type="password"], input[name="password"]').first
            await pwd_input.wait_for(timeout=10000)
            await pwd_input.fill(password)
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

            storage_path.parent.mkdir(parents=True, exist_ok=True)
            await context.storage_state(path=str(storage_path))
            logger.info("Login Threads berhasil dan session disimpan ke %s", storage_path)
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

    def _threads_query_pool(self) -> list[str]:
        """Exact URL query plus broader Claude keywords for fresher Threads recall."""
        pool = list(self._build_threads_queries())
        joined = " ".join(pool).lower()
        if "claude" in joined:
            for extra in ("claude referral", "claude guest pass", "claude invite"):
                if extra not in pool:
                    pool.append(extra)
        return pool

    async def _scrape_threads_live_tab(
        self, context: Any, query: str, slot: Any
    ) -> list[SocialPost]:
        """Keep persistent Threads Search tab open per session and reload fast."""
        target_url = f"https://www.threads.com/search?q={quote_plus(query)}&serp_type=recent"
        slot_key = (slot.index, query)
        page = self._live_pages.get(slot_key)
        is_first_load = page is None or page.is_closed()
        if is_first_load:
            page = await context.new_page()
            self._live_pages[slot_key] = page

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
            self._live_pages.pop(slot_key, None)
            raise

    async def _fetch_via_playwright(self) -> list[SocialPost]:
        now = time.monotonic()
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
            queries = self._threads_query_pool()
            if queries:
                query = queries[self._query_cursor % len(queries)]
                self._query_cursor = (self._query_cursor + 1) % len(queries)
                try:
                    if self.settings.fast_mode:
                        for p in await self._scrape_threads_live_tab(
                            context, query, slot
                        ):
                            slot_posts[p.post_id] = p
                    else:
                        search_url = (
                            f"https://www.threads.com/search?q={quote_plus(query)}&serp_type=recent"
                        )
                        for p in await self._scrape_threads_url(
                            context, search_url, f"search:{query}", click_recent=True
                        ):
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
                self._sessions.record_empty(slot, "0 post", threshold=2)
                logger.warning("Threads sesi %s mengembalikan 0 post.", slot.label)

        if active_context is not None:
            run_secondary = (not self.settings.fast_mode) or (
                (now - self._last_secondary_mono)
                >= self.settings.secondary_scan_interval_seconds
            )
            if run_secondary:
                self._last_secondary_mono = now
                if self.settings.threads_scan_home:
                    try:
                        for p in await self._scrape_threads_url(
                            active_context, "https://www.threads.com/", "home", click_recent=False
                        ):
                            collected[p.post_id] = p
                    except Exception as exc:
                        logger.warning("Threads Home scan skipped: %s", exc)

                for handle in self.settings.threads_watch_profiles[:3]:
                    try:
                        for p in await self._scrape_threads_url(
                            active_context,
                            f"https://www.threads.com/@{handle}",
                            f"@{handle}",
                            click_recent=False,
                        ):
                            collected[p.post_id] = p
                    except Exception as exc:
                        logger.warning("Threads profil @%s scan skipped: %s", handle, exc)
            return list(collected.values())

        if not attempted_any:
            if self._sessions.all_cooling():
                logger.info(
                    "Threads: semua sesi sedang cooldown (%s); scan dilewati.",
                    self._sessions.status_summary(),
                )
            return []
        if last_err is not None:
            raise last_err
        return []

    async def fetch_recent_posts(self) -> list[SocialPost]:
        ready, _ = self.status_summary()
        if not ready:
            return []

        if self.settings.threads_access_token:
            posts = await self._fetch_via_api()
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
