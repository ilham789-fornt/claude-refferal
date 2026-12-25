from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from .config import Settings
from .extractor import compile_extra_patterns, extract_matches_from_post, is_post_fresh
from .gemini_agent import GeminiAgent
from .link_checker import ClaudeLinkChecker
from .models import LinkStatus, Platform, PlatformScanResult, ReferralMatch, SocialPost
from .scrapers.base import BaseScraper
from .storage import ReferralStorage

logger = logging.getLogger(__name__)

NotifyCallback = Callable[[ReferralMatch], Awaitable[None]]
StatusChangeCallback = Callable[[ReferralMatch, LinkStatus, LinkStatus], Awaitable[None]]


class ReferralMonitor:
    """Runs periodic social media scans every N seconds, checks link health, and notifies."""

    def __init__(
        self,
        settings: Settings,
        storage: ReferralStorage,
        scrapers: list[BaseScraper],
        on_match: NotifyCallback,
        link_checker: ClaudeLinkChecker | None = None,
        on_status_change: StatusChangeCallback | None = None,
        gemini_agent: GeminiAgent | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.scrapers = scrapers
        self.on_match = on_match
        self.link_checker = link_checker or ClaudeLinkChecker(settings)
        self.on_status_change = on_status_change
        self.gemini_agent = gemini_agent

        self._extra_patterns = compile_extra_patterns(settings.extra_referral_regex)
        self._scan_lock = asyncio.Lock()
        self._recheck_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_recheck_mono: float = time.monotonic()

        self.last_scan_at: datetime | None = None
        self.last_results: dict[Platform, PlatformScanResult] = {}

    async def check_single_match(self, match: ReferralMatch) -> ReferralMatch:
        """Check and attach live link status to a ReferralMatch."""
        result = await self.link_checker.check_url(match.referral_url)
        match.link_status = result.status
        match.status_reason = result.reason
        match.last_checked_at = result.checked_at
        if match.id is not None:
            updated = await self.storage.update_link_status(
                match.id,
                result.status,
                result.reason,
                result.checked_at,
            )
            if updated is not None:
                return updated
        return match

    async def scan_once(self) -> tuple[list[ReferralMatch], list[PlatformScanResult]]:
        """Execute one scan across all scrapers, auto-check new links, store, and notify."""
        async with self._scan_lock:
            stats_before = await self.storage.get_stats()
            is_initial_seed = stats_before["total"] == 0

            async def run_scraper(
                scraper: BaseScraper,
            ) -> tuple[PlatformScanResult, list[SocialPost]]:
                ready, reason = scraper.status_summary()
                if not ready:
                    return (
                        PlatformScanResult(
                            platform=scraper.platform,
                            skipped_reason=reason,
                        ),
                        [],
                    )
                try:
                    posts = await asyncio.wait_for(
                        scraper.fetch_recent_posts(),
                        timeout=45.0,
                    )
                    return (
                        PlatformScanResult(
                            platform=scraper.platform,
                            posts_scanned=len(posts),
                        ),
                        posts,
                    )
                except asyncio.TimeoutError:
                    logger.warning("Scraper timeout (>45s) on %s", scraper.platform.value)
                    return (
                        PlatformScanResult(
                            platform=scraper.platform,
                            error="Timeout (>45s)",
                        ),
                        [],
                    )
                except Exception as exc:
                    mod = exc.__class__.__module__
                    if isinstance(exc, (OSError, TimeoutError)) or mod.startswith(("httpx", "playwright")):
                        logger.warning(
                            "Scraper warning on %s: %s", scraper.platform.value, exc
                        )
                    else:
                        logger.exception("Scraper error on %s", scraper.platform.value)
                    return (
                        PlatformScanResult(
                            platform=scraper.platform,
                            error=str(exc),
                        ),
                        [],
                    )

            tasks = [asyncio.create_task(run_scraper(s)) for s in self.scrapers]

            new_matches: list[ReferralMatch] = []
            results: list[PlatformScanResult] = []
            seen_in_cycle: set[str] = set()
            notified_count = 0

            async def _check_with_timeout(m: ReferralMatch) -> None:
                if not self.settings.auto_check_links:
                    return
                try:
                    await asyncio.wait_for(
                        self.check_single_match(m),
                        timeout=float(self.settings.link_check_timeout_seconds),
                    )
                except asyncio.TimeoutError:
                    m.link_status = LinkStatus.UNKNOWN
                    m.status_reason = (
                        f"Cek cepat >{self.settings.link_check_timeout_seconds}s — tekan Cek Status"
                    )

            for done_task in asyncio.as_completed(tasks):
                result, posts = await done_task
                unseen_posts = await self.storage.filter_unseen_posts(posts)
                platform_candidates: list[ReferralMatch] = []
                checked_posts_log: list[tuple[Platform, str, str]] = []

                for post in unseen_posts:
                    if not is_post_fresh(
                        post,
                        max_age_hours=self.settings.max_post_age_hours,
                        max_age_minutes=self.settings.max_post_age_minutes,
                    ):
                        checked_posts_log.append((post.platform, post.post_url, "stale"))
                        continue
                    extracted = extract_matches_from_post(
                        post,
                        strict_url_only=self.settings.referral_strict_url_only,
                        extra_patterns=self._extra_patterns,
                    )
                    if not extracted and self.gemini_agent is not None:
                        extracted = await self.gemini_agent.extract_matches_from_post(
                            post,
                            strict_url_only=self.settings.referral_strict_url_only,
                            extra_patterns=self._extra_patterns,
                        )
                    if not extracted:
                        checked_posts_log.append((post.platform, post.post_url, "no_valid_referral"))
                        continue

                    checked_posts_log.append((post.platform, post.post_url, "matched"))
                    for match in extracted:
                        dedup_key = (
                            match.referral_url
                            if self.settings.dedup_by_referral_url
                            else f"{match.platform.value}:{match.post_url}:{match.referral_url}"
                        )
                        if dedup_key in seen_in_cycle:
                            continue

                        if await self.storage.is_duplicate(
                            match,
                            dedup_by_referral_url=self.settings.dedup_by_referral_url,
                        ):
                            continue

                        seen_in_cycle.add(dedup_key)
                        platform_candidates.append(match)

                if checked_posts_log:
                    await self.storage.mark_posts_seen(checked_posts_log)

                if platform_candidates and self.settings.auto_check_links:
                    await asyncio.gather(
                        *(_check_with_timeout(m) for m in platform_candidates)
                    )

                for match in platform_candidates:
                    is_new = await self.storage.record_if_new(
                        match,
                        dedup_by_referral_url=self.settings.dedup_by_referral_url,
                    )
                    if not is_new:
                        continue

                    result.matches_found += 1
                    new_matches.append(match)

                    should_notify = (
                        self.settings.notify_used_links
                        or match.link_status != LinkStatus.USED
                    )
                    if (
                        is_initial_seed
                        and notified_count >= self.settings.max_initial_notifications
                    ):
                        should_notify = False

                    if should_notify:
                        notified_count += 1
                        try:
                            await self.on_match(match)
                        except Exception:
                            logger.exception(
                                "Failed to deliver Telegram notification for %s",
                                match.referral_url,
                            )

                results.append(result)
                self.last_results[result.platform] = result

            self.last_scan_at = datetime.now(timezone.utc)
            return new_matches, results

    async def recheck_links(
        self,
        limit: int | None = None,
        stale_seconds: int | None = None,
        notify_changes: bool = True,
    ) -> list[tuple[ReferralMatch, LinkStatus, LinkStatus]]:
        """Re-check stored available/unknown links and return (updated_match, old_status, new_status)."""
        async with self._recheck_lock:
            batch_limit = limit or self.settings.recheck_batch_size
            max_age = (
                self.settings.recheck_interval_seconds
                if stale_seconds is None
                else stale_seconds
            )
            candidates = await self.storage.list_links_for_recheck(
                limit=batch_limit, stale_seconds=max_age
            )
            changes: list[tuple[ReferralMatch, LinkStatus, LinkStatus]] = []
            for match in candidates:
                old_status = match.link_status
                updated = await self.check_single_match(match)
                new_status = updated.link_status
                if new_status != old_status:
                    changes.append((updated, old_status, new_status))
                    if (
                        notify_changes
                        and self.settings.notify_status_changes
                        and self.on_status_change is not None
                    ):
                        try:
                            await self.on_status_change(updated, old_status, new_status)
                        except Exception:
                            logger.exception(
                                "Failed to notify status change for match #%s", updated.id
                            )
            self._last_recheck_mono = time.monotonic()
            return changes

    async def _loop(self) -> None:
        logger.info(
            "Starting 30s monitor loop (interval=%ss, auto_check=%s)",
            self.settings.poll_interval_seconds,
            self.settings.auto_check_links,
        )
        while not self._stop_event.is_set():
            if not await self.storage.is_paused():
                await self.scan_once()
                if (
                    self.settings.auto_check_links
                    and (time.monotonic() - self._last_recheck_mono)
                    >= self.settings.recheck_interval_seconds
                ):
                    await self.recheck_links(notify_changes=True)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.settings.poll_interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop(), name="referral-monitor-loop")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self.link_checker.close()
        if self.gemini_agent is not None:
            await self.gemini_agent.close()
        for scraper in self.scrapers:
            await scraper.close()
