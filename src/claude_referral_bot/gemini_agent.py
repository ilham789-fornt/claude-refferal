from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from .config import Settings
from .extractor import extract_matches_from_post, is_claude_referral_url, normalize_referral_url
from .models import Platform, ReferralMatch, SocialPost
from .scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

AI_CUE_KEYWORDS = (
    "referral",
    "refferal",
    "referal",
    "reff",
    "invite",
    "guest pass",
    "free pass",
    "pass",
    "gratis",
    "free pro",
    "7 day",
    "7 days",
    "7 hari",
    "kode",
    "code",
    "redeem",
    "claim",
    "[.]",
    "(dot)",
    "dot ai",
)


def _strip_code_fences(raw: str) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


class GeminiAgent:
    """Low-cost Gemini Flash-Lite agent for obfuscated extraction and throttled web search."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._day_key: str = ""
        self._extract_calls_today: int = 0
        self._search_calls_today: int = 0
        self._last_web_discovery_mono: float = 0.0
        self._cooldown_until_mono: float = 0.0

    def _roll_day_if_needed(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._day_key != today:
            self._day_key = today
            self._extract_calls_today = 0
            self._search_calls_today = 0

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=max(10.0, float(self.settings.request_timeout_seconds)),
            )
        return self._client

    def extractor_status_summary(self) -> tuple[bool, str]:
        if not self.settings.gemini_api_key:
            return False, "Nonaktif (isi GEMINI_API_KEY dari aistudio.google.com)"
        if not self.settings.gemini_ai_extractor:
            return False, "Dinonaktifkan di .env (GEMINI_AI_EXTRACTOR=false)"
        self._roll_day_if_needed()
        return (
            True,
            f"Aktif ({self.settings.gemini_model} | {self._extract_calls_today}/{self.settings.gemini_max_daily_calls} hari ini)",
        )

    def discovery_status_summary(self) -> tuple[bool, str]:
        if not self.settings.gemini_api_key:
            return False, "Nonaktif (isi GEMINI_API_KEY)"
        if not self.settings.gemini_web_discovery:
            return False, "Dinonaktifkan di .env (GEMINI_WEB_DISCOVERY=false)"
        self._roll_day_if_needed()
        return (
            True,
            f"Aktif ({self.settings.gemini_model} + Google Search tiap {self.settings.gemini_web_search_interval_seconds}s | {self._search_calls_today}/{self.settings.gemini_max_daily_searches} hari ini)",
        )

    @staticmethod
    def is_promising_for_ai(post: SocialPost) -> bool:
        text = str(post.text or "").strip()
        if len(text) < 15:
            return False
        low = text.lower()
        if "claude" not in low and "anthropic" not in low:
            return False
        return any(kw in low for kw in AI_CUE_KEYWORDS)

    async def _call_generate_content(self, body: dict[str, Any]) -> dict[str, Any] | None:
        if not self.settings.gemini_api_key:
            return None
        if time.monotonic() < self._cooldown_until_mono:
            return None

        model = quote(self.settings.gemini_model or "gemini-2.5-flash-lite", safe="")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            f"?key={quote(self.settings.gemini_api_key, safe='')}"
        )
        client = self._get_client()
        resp = await client.post(url, json=body)
        if resp.status_code in {429, 503}:
            self._cooldown_until_mono = time.monotonic() + 120.0
            raise RuntimeError(f"Gemini rate-limit/unavailable (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:120]}")
        return resp.json()

    async def extract_matches_from_post(
        self,
        post: SocialPost,
        strict_url_only: bool = False,
        extra_patterns: Iterable[re.Pattern[str]] = (),
    ) -> list[ReferralMatch]:
        if not self.settings.gemini_api_key or not self.settings.gemini_ai_extractor:
            return []
        if not self.is_promising_for_ai(post):
            return []

        self._roll_day_if_needed()
        if self._extract_calls_today >= self.settings.gemini_max_daily_calls:
            return []
        self._extract_calls_today += 1

        urls_hint = ", ".join((post.candidate_urls or [])[:6])
        prompt_parts = [
            "You extract genuine Claude referral or invite links shared in social media posts.",
            "Rules:",
            "- Only return full Claude referral/invite URLs directly present, obfuscated (e.g. claude[.]ai/referral/CODE), or explicitly split inside the post.",
            "- NEVER invent, guess, or complete a code that is not present.",
            "- If the post is only asking for a link or discussing Claude without sharing a specific referral code/URL, return empty array.",
            '- Output strict JSON only: {"referral_urls": ["https://claude.ai/referral/..."]}',
            "",
            f"Post Author: {post.author or 'unknown'}",
            f"Post Text:\n{(post.text or '')[:900]}",
        ]
        if urls_hint:
            prompt_parts.append(f"Attached URLs: {urls_hint}")

        try:
            payload = await self._call_generate_content(
                {
                    "contents": [{"parts": [{"text": "\n".join(prompt_parts)}]}],
                    "generationConfig": {
                        "temperature": 0,
                        "maxOutputTokens": 256,
                        "responseMimeType": "application/json",
                    },
                }
            )
        except Exception as exc:
            logger.warning("Gemini AI extractor skipped: %s", exc)
            return []

        if not payload:
            return []
        raw_text = (
            payload.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
        )
        if not raw_text:
            return []

        try:
            parsed = json.loads(_strip_code_fences(raw_text))
            raw_urls = parsed.get("referral_urls") if isinstance(parsed, dict) else []
            if not isinstance(raw_urls, list):
                return []
        except Exception:
            return []

        valid_urls: list[str] = []
        patterns = list(extra_patterns)
        for u in raw_urls:
            norm = normalize_referral_url(str(u))
            if norm and is_claude_referral_url(
                norm,
                post.text,
                strict_url_only=strict_url_only,
                extra_patterns=patterns,
            ):
                valid_urls.append(norm)

        if not valid_urls:
            return []

        augmented = SocialPost(
            platform=post.platform,
            post_id=post.post_id,
            post_url=post.post_url,
            author=post.author,
            text=post.text,
            candidate_urls=[*(post.candidate_urls or []), *valid_urls],
            source_context=post.source_context,
            created_at=post.created_at,
        )
        return extract_matches_from_post(
            augmented, strict_url_only=strict_url_only, extra_patterns=patterns
        )

    async def discover_web_posts(self) -> list[SocialPost]:
        if not self.settings.gemini_api_key or not self.settings.gemini_web_discovery:
            return []

        now = time.monotonic()
        if (
            self._last_web_discovery_mono > 0
            and (now - self._last_web_discovery_mono)
            < self.settings.gemini_web_search_interval_seconds
        ):
            return []

        self._roll_day_if_needed()
        if self._search_calls_today >= self.settings.gemini_max_daily_searches:
            return []

        self._last_web_discovery_mono = now
        self._search_calls_today += 1

        query_list = ", ".join((self.settings.search_queries or ["claude.ai/referral"])[:3])
        prompt = "\n".join(
            [
                f"Search the public web right now for very recent posts, blogs, pastebins, forums, or GitHub/Reddit/social pages sharing active Claude referral or guest pass links matching: {query_list}.",
                "Return up to 10 findings as a JSON array of objects with fields: post_url, referral_url, author, snippet.",
                "Only include real URLs actually observed in search results; never invent referral codes.",
            ]
        )
        payload = await self._call_generate_content(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "tools": [{"google_search": {}}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 700},
            }
        )
        if not payload:
            return []
        return self.parse_discovery_response(payload)

    @staticmethod
    def parse_discovery_response(payload: dict[str, Any]) -> list[SocialPost]:
        candidate = (payload.get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts", [])
        parts_text = "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()

        posts: list[SocialPost] = []
        seen: set[str] = set()

        m = re.search(r"\[[\s\S]*\]", _strip_code_fences(parts_text))
        if m:
            try:
                items = json.loads(m.group(0))
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        ref_url = str(item.get("referral_url", "")).strip()
                        post_url = str(item.get("post_url", "") or ref_url).strip()
                        if not post_url or post_url in seen:
                            continue
                        seen.add(post_url)
                        posts.append(
                            SocialPost(
                                platform=Platform.WEB,
                                post_id=post_url[-48:],
                                post_url=post_url,
                                author=str(item.get("author") or "web-discovery").strip(),
                                text=f"{item.get('snippet', '')}\n{ref_url}".strip(),
                                candidate_urls=[ref_url] if ref_url else [],
                                source_context="gemini-search",
                                created_at=datetime.now(timezone.utc),
                            )
                        )
            except Exception:
                pass

        chunks = candidate.get("groundingMetadata", {}).get("groundingChunks", []) or []
        for chunk in chunks:
            web = chunk.get("web") if isinstance(chunk, dict) else None
            if not isinstance(web, dict):
                continue
            uri = str(web.get("uri", "")).strip()
            title = str(web.get("title", "")).strip()
            if not uri or uri in seen:
                continue
            seen.add(uri)
            posts.append(
                SocialPost(
                    platform=Platform.WEB,
                    post_id=uri[-48:],
                    post_url=uri,
                    author=title or "gemini-grounding",
                    text=f"{title}\n{parts_text}"[:600],
                    candidate_urls=[uri],
                    source_context="gemini-search",
                    created_at=datetime.now(timezone.utc),
                )
            )
        return posts

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None


class GeminiWebDiscoveryScraper(BaseScraper):
    platform = Platform.WEB

    def __init__(self, agent: GeminiAgent) -> None:
        self.agent = agent

    def status_summary(self) -> tuple[bool, str]:
        return self.agent.discovery_status_summary()

    async def fetch_recent_posts(self) -> list[SocialPost]:
        return await self.agent.discover_web_posts()

    async def close(self) -> None:
        return None
