from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

import httpx

from ..config import Settings
from ..extractor import parse_social_timestamp
from ..models import Platform, SocialPost
from .base import BaseScraper, resolve_post_short_urls

logger = logging.getLogger(__name__)

SECONDARY_CUES = ("referral", "refferal", "invite", "guest pass", "pass", "redeem", "code")


class BlueskyScraper(BaseScraper):
    """Real-time Bluesky monitor using Jetstream WebSocket firehose + optional Search API."""

    platform = Platform.BLUESKY

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._buffer: deque[SocialPost] = deque(maxlen=100)
        self._ws_task: asyncio.Task[None] | None = None
        self._ws_stopped = False
        self._access_jwt: str | None = None
        self._jwt_fetched_mono: float = 0.0
        self._last_api_search_mono: float = 0.0
        self._query_cursor: int = 0

    def status_summary(self) -> tuple[bool, str]:
        if not self.settings.bluesky_enabled:
            return False, "Dinonaktifkan di .env"
        if self.settings.bsky_identifier and self.settings.bsky_app_password:
            return True, "Aktif (Jetstream Real-Time + Bluesky Search API)"
        return True, "Aktif (Jetstream WebSocket Real-Time)"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=float(self.settings.request_timeout_seconds),
                follow_redirects=True,
            )
        return self._client

    @staticmethod
    def parse_jetstream_event(event: dict[str, Any]) -> SocialPost | None:
        if not isinstance(event, dict) or event.get("kind") != "commit":
            return None
        commit = event.get("commit") or {}
        if commit.get("operation") != "create":
            return None
        collection = commit.get("collection")
        if collection and collection != "app.bsky.feed.post":
            return None

        record = commit.get("record") or {}
        text = str(record.get("text") or "")
        urls: list[str] = []
        for facet in record.get("facets") or []:
            for feat in facet.get("features") or []:
                uri = feat.get("uri") if isinstance(feat, dict) else None
                if uri:
                    urls.append(str(uri))
        ext_uri = (
            (record.get("embed") or {}).get("external", {}).get("uri")
            if isinstance(record.get("embed"), dict)
            else None
        )
        if ext_uri:
            urls.append(str(ext_uri))

        haystack = f"{text} {' '.join(urls)}".lower()
        if "claude.ai" not in haystack and "claude" not in haystack:
            return None
        if not (
            "claude.ai/" in haystack
            or "anthropic.com/" in haystack
            or any(c in haystack for c in SECONDARY_CUES)
        ):
            return None

        did = str(event.get("did") or "").strip()
        rkey = str(commit.get("rkey") or "").strip()
        if not did or not rkey:
            return None

        created_raw = str(record.get("createdAt") or "").strip()
        created_at = parse_social_timestamp(created_raw) if created_raw else None
        return SocialPost(
            platform=Platform.BLUESKY,
            post_id=f"{did}:{rkey}",
            post_url=f"https://bsky.app/profile/{did}/post/{rkey}",
            author=did,
            text=text,
            candidate_urls=urls,
            source_context="jetstream",
            created_at=created_at or datetime.now(timezone.utc),
        )

    @staticmethod
    def parse_search_posts(payload: dict[str, Any]) -> list[SocialPost]:
        posts: list[SocialPost] = []
        for item in payload.get("posts") or []:
            uri = str(item.get("uri") or "").strip()
            author_obj = item.get("author") or {}
            author_handle = str(author_obj.get("handle") or author_obj.get("did") or "unknown")
            rkey = uri.rsplit("/", 1)[-1]
            if not rkey:
                continue
            record = item.get("record") or {}
            urls: list[str] = []
            for facet in record.get("facets") or []:
                for feat in facet.get("features") or []:
                    u = feat.get("uri") if isinstance(feat, dict) else None
                    if u:
                        urls.append(str(u))
            ext_uri = (
                (item.get("embed") or {}).get("external", {}).get("uri")
                if isinstance(item.get("embed"), dict)
                else None
            )
            if ext_uri:
                urls.append(str(ext_uri))

            created_raw = str(record.get("createdAt") or "").strip()
            posts.append(
                SocialPost(
                    platform=Platform.BLUESKY,
                    post_id=uri,
                    post_url=f"https://bsky.app/profile/{author_handle}/post/{rkey}",
                    author=f"@{author_handle.lstrip('@')}",
                    text=str(record.get("text") or ""),
                    candidate_urls=urls,
                    source_context="bsky-search",
                    created_at=parse_social_timestamp(created_raw) if created_raw else None,
                )
            )
        return posts

    async def _jetstream_loop(self) -> None:
        try:
            import aiohttp
        except ImportError:
            return

        backoff = 5.0
        while not self._ws_stopped:
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(
                        self.settings.bluesky_jetstream_url,
                        heartbeat=30.0,
                        timeout=15.0,
                    ) as ws:
                        backoff = 5.0
                        async for msg in ws:
                            if self._ws_stopped:
                                break
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                continue
                            raw = msg.data
                            if "claude" not in raw.lower():
                                continue
                            try:
                                event = json.loads(raw)
                                post = self.parse_jetstream_event(event)
                                if post is not None:
                                    self._buffer.append(post)
                            except Exception:
                                continue
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Bluesky Jetstream reconnect (%s): %s", backoff, exc)

            if self._ws_stopped:
                break
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2)

    def _ensure_jetstream(self) -> None:
        if self._ws_stopped or not self.settings.bluesky_jetstream_url:
            return
        if self._ws_task is None or self._ws_task.done():
            self._ws_task = asyncio.create_task(
                self._jetstream_loop(), name="bluesky-jetstream"
            )

    async def _fetch_via_search_api(self) -> list[SocialPost]:
        if not self.settings.bsky_identifier or not self.settings.bsky_app_password:
            return []
        client = self._get_client()
        if not self._access_jwt or (time.monotonic() - self._jwt_fetched_mono) >= 3000:
            resp = await client.post(
                "https://bsky.social/xrpc/com.atproto.server.createSession",
                json={
                    "identifier": self.settings.bsky_identifier,
                    "password": self.settings.bsky_app_password,
                },
            )
            if resp.status_code >= 400:
                return []
            self._access_jwt = resp.json().get("accessJwt")
            self._jwt_fetched_mono = time.monotonic()

        if not self._access_jwt:
            return []
        queries = self.settings.search_queries or ["claude.ai/referral"]
        q = queries[self._query_cursor % len(queries)]
        self._query_cursor = (self._query_cursor + 1) % len(queries)

        resp = await client.get(
            "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts",
            params={"q": q, "sort": "latest", "limit": "25"},
            headers={"Authorization": f"Bearer {self._access_jwt}"},
        )
        if resp.status_code >= 400:
            return []
        return self.parse_search_posts(resp.json())

    async def fetch_recent_posts(self) -> list[SocialPost]:
        if not self.settings.bluesky_enabled:
            return []
        self._ws_stopped = False
        self._ensure_jetstream()

        collected: dict[str, SocialPost] = {}
        while self._buffer:
            p = self._buffer.popleft()
            collected[p.post_id] = p

        now = time.monotonic()
        cooldown = float(max(20, self.settings.secondary_scan_interval_seconds))
        if (
            self.settings.bsky_identifier
            and self.settings.bsky_app_password
            and (now - self._last_api_search_mono) >= cooldown
        ):
            self._last_api_search_mono = now
            try:
                for p in await self._fetch_via_search_api():
                    collected[p.post_id] = p
            except Exception:
                pass

        posts = list(collected.values())
        if self.settings.resolve_short_urls and posts:
            await resolve_post_short_urls(posts, self._get_client())
        return posts

    async def close(self) -> None:
        self._ws_stopped = True
        if self._ws_task is not None:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
