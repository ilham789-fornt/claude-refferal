from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from .config import Settings
from .models import LinkStatus

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

ANTI_BOT_BODY_MARKERS = (
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "checking your browser before accessing",
    "challenges.cloudflare.com",
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "enable javascript and cookies to continue",
)

USED_OR_EXPIRED_PHRASES = (
    "already been redeemed",
    "already redeemed",
    "already been claimed",
    "already claimed",
    "already been used",
    "already used",
    "already accepted",
    "referral has expired",
    "invite has expired",
    "link has expired",
    "pass has expired",
    "offer has expired",
    "has expired",
    "expired referral",
    "expired invite",
    "no longer valid",
    "is not valid",
    "not a valid referral",
    "invalid referral",
    "invalid invite",
    "invalid code",
    "not found",
    "limit has been reached",
    "limit reached",
    "maximum number of redemptions",
    "all invites have been claimed",
    "all passes have been claimed",
    "redemption limit",
    "no longer available",
    "unavailable",
)

AVAILABLE_PHRASES = (
    "you've been invited",
    "you have been invited",
    "invited you to try claude",
    "invited you to claude",
    "accept invite",
    "accept invitation",
    "claim your",
    "claim invite",
    "claim referral",
    "claim pass",
    "redeem your",
    "redeem invite",
    "redeem pass",
    "redeem referral",
    "free month of claude",
    "free trial",
    "guest pass",
)

ERROR_QUERY_VALUES = {"expired", "used", "redeemed", "invalid", "claimed", "limit_reached", "not_found"}


class _VisibleTextExtractor(HTMLParser):
    """Extract visible text and meta/title strings from HTML while ignoring script/style."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self.text_parts: list[str] = []
        self.meta_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in {"script", "style", "noscript"}:
            self._skip_depth += 1
            return
        if tag_l == "meta":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            key = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if key in {"description", "og:title", "og:description", "twitter:title", "twitter:description"}:
                content = attr_map.get("content", "").strip()
                if content:
                    self.meta_parts.append(content)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            stripped = data.strip()
            if stripped:
                self.text_parts.append(stripped)

    def combined_text(self) -> str:
        return " ".join([*self.meta_parts, *self.text_parts])


def extract_visible_text(html_body: str) -> str:
    """Parse HTML and return visible text + descriptive meta tags."""
    parser = _VisibleTextExtractor()
    try:
        parser.feed(html_body)
        parser.close()
    except Exception:
        return html_body
    return parser.combined_text()


def _has_anti_bot_challenge(
    status_code: int, raw_body: str, headers: Mapping[str, str]
) -> bool:
    lower_headers = {k.lower(): v.lower() for k, v in headers.items()}
    if lower_headers.get("cf-mitigated") == "challenge":
        return True
    lower_body = raw_body.lower()
    if status_code in {403, 503} and (
        "cloudflare" in lower_headers.get("server", "")
        or "cloudflare" in lower_body
        or "captcha" in lower_body
    ):
        return True
    return any(marker in lower_body for marker in ANTI_BOT_BODY_MARKERS)


def analyze_page_text(
    status_code: int,
    final_url: str,
    visible_text: str,
    raw_body: str = "",
    headers: Mapping[str, str] | None = None,
) -> tuple[LinkStatus, str]:
    """Classify a checked referral URL into AVAILABLE, USED, or UNKNOWN."""
    hdrs = headers or {}
    if _has_anti_bot_challenge(status_code, raw_body or visible_text, hdrs):
        return (
            LinkStatus.UNKNOWN,
            "Terhalang proteksi anti-bot/Cloudflare — tidak dapat dicek otomatis",
        )

    if status_code in {404, 410}:
        return LinkStatus.USED, f"Link tidak ditemukan / sudah tidak aktif (HTTP {status_code})"

    if status_code == 429:
        return LinkStatus.UNKNOWN, "Rate limit dari server saat mengecek (HTTP 429)"

    if status_code >= 500:
        return LinkStatus.UNKNOWN, f"Server bermasalah sementara (HTTP {status_code})"

    parsed = urlparse(final_url)
    path_lower = parsed.path.lower()
    qs = parse_qs(parsed.query)

    for err_key in ("error", "status", "reason"):
        for val in qs.get(err_key, []):
            if val.lower() in ERROR_QUERY_VALUES:
                return LinkStatus.USED, f"Redirect error status: {val}"

    if any(seg in path_lower for seg in ("/expired", "/invalid", "/error", "/404")):
        return LinkStatus.USED, f"Redirect ke halaman tidak aktif ({parsed.path})"

    lower_text = " ".join(visible_text.lower().split())

    for phrase in USED_OR_EXPIRED_PHRASES:
        if phrase in lower_text:
            return LinkStatus.USED, f"Terdeteksi keterangan: '{phrase}'"

    for phrase in AVAILABLE_PHRASES:
        if phrase in lower_text:
            return LinkStatus.AVAILABLE, f"Halaman undangan aktif ('{phrase}')"

    if "/login" in path_lower or "/oauth" in path_lower or "sign in to claude" in lower_text:
        return (
            LinkStatus.UNKNOWN,
            "Dialihkan ke halaman login — status perlu dicek manual",
        )

    if status_code == 200 and not lower_text.strip():
        return (
            LinkStatus.UNKNOWN,
            "Konten dirender via JS/SPA — aktifkan Playwright atau cek manual",
        )

    return LinkStatus.UNKNOWN, f"Status halaman belum konklusif (HTTP {status_code})"


@dataclass(slots=True)
class LinkCheckResult:
    url: str
    status: LinkStatus
    reason: str
    checked_at: datetime


class ClaudeLinkChecker:
    """Checks whether discovered Claude referral links are still active or already used."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._semaphore = asyncio.Semaphore(3)
        self._pw = None
        self._browser = None
        self._context = None

    def _get_client(self) -> "httpx.AsyncClient":
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(
                timeout=self.settings.request_timeout_seconds,
                follow_redirects=True,
                max_redirects=5,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
        return self._client

    async def _check_via_playwright(self, url: str) -> tuple[LinkStatus, str] | None:
        """Passively render page in headless browser if SPA, stopping if anti-bot appears."""
        try:
            if self._context is None:
                from playwright.async_api import async_playwright

                self._pw = await async_playwright().start()
                self._browser = await self._pw.chromium.launch(
                    headless=self.settings.playwright_headless
                )
                self._context = await self._browser.new_context(
                    viewport={"width": 1280, "height": 800}
                )
            page = await self._context.new_page()
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=18000)
                status_code = resp.status if resp else 200
                await page.wait_for_timeout(2000)
                raw_html = await page.content()
                visible_text = await page.inner_text("body")
                return analyze_page_text(
                    status_code=status_code,
                    final_url=page.url,
                    visible_text=visible_text,
                    raw_body=raw_html,
                )
            finally:
                await page.close()
        except Exception as exc:
            logger.debug("Playwright link check failed for %s: %s", url, exc)
            return None

    async def check_url(self, url: str) -> LinkCheckResult:
        """Check whether a referral URL is available, used/expired, or unknown."""
        now = datetime.now(timezone.utc)
        async with self._semaphore:
            try:
                client = self._get_client()
                resp = await client.get(url)
                raw_body = resp.text or ""
                visible_text = (
                    raw_body
                    if "application/json" in resp.headers.get("content-type", "").lower()
                    else extract_visible_text(raw_body)
                )
                status, reason = analyze_page_text(
                    status_code=resp.status_code,
                    final_url=str(resp.url),
                    visible_text=visible_text,
                    raw_body=raw_body,
                    headers=resp.headers,
                )

                # If HTTP returned a generic SPA shell and Playwright link check is enabled,
                # inspect rendered DOM passively (never bypassing anti-bot challenges).
                if (
                    status == LinkStatus.UNKNOWN
                    and self.settings.link_check_use_playwright
                    and not _has_anti_bot_challenge(resp.status_code, raw_body, resp.headers)
                ):
                    pw_res = await self._check_via_playwright(url)
                    if pw_res is not None:
                        status, reason = pw_res

                return LinkCheckResult(
                    url=url,
                    status=status,
                    reason=reason,
                    checked_at=datetime.now(timezone.utc),
                )
            except Exception as exc:
                logger.debug("HTTP check failed for %s: %s", url, exc)
                return LinkCheckResult(
                    url=url,
                    status=LinkStatus.UNKNOWN,
                    reason=f"Gagal menghubungi URL ({type(exc).__name__})",
                    checked_at=now,
                )

    async def close(self) -> None:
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
