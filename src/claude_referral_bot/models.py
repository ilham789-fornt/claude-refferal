from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class Platform(str, Enum):
    X = "x"
    THREADS = "threads"
    REDDIT = "reddit"
    BLUESKY = "bluesky"
    HACKERNEWS = "hackernews"
    MASTODON = "mastodon"
    GITHUB = "github"
    WEB = "web"

    @property
    def label(self) -> str:
        return {
            Platform.X: "X (Twitter)",
            Platform.THREADS: "Threads",
            Platform.REDDIT: "Reddit",
            Platform.BLUESKY: "Bluesky",
            Platform.HACKERNEWS: "Hacker News",
            Platform.MASTODON: "Mastodon",
            Platform.GITHUB: "GitHub",
            Platform.WEB: "Web Search (Gemini AI)",
        }[self]

    @property
    def badge(self) -> str:
        return {
            Platform.X: "𝕏",
            Platform.THREADS: "🧵",
            Platform.REDDIT: "👽",
            Platform.BLUESKY: "🦋",
            Platform.HACKERNEWS: "🟧",
            Platform.MASTODON: "🐘",
            Platform.GITHUB: "🐙",
            Platform.WEB: "🌐",
        }[self]


class LinkStatus(str, Enum):
    AVAILABLE = "available"
    USED = "used"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            LinkStatus.AVAILABLE: "Belum Dipakai (Aktif)",
            LinkStatus.USED: "Sudah Dipakai / Expired",
            LinkStatus.UNKNOWN: "Perlu Cek Manual",
        }[self]

    @property
    def badge(self) -> str:
        return {
            LinkStatus.AVAILABLE: "🟢",
            LinkStatus.USED: "🔴",
            LinkStatus.UNKNOWN: "🟡",
        }[self]


@dataclass(slots=True)
class SocialPost:
    """Raw post fetched from a social media platform."""

    platform: Platform
    post_id: str
    post_url: str
    author: str
    text: str
    candidate_urls: list[str] = field(default_factory=list)
    source_context: str = ""
    created_at: datetime | None = None


@dataclass(slots=True)
class ReferralMatch:
    """A validated referral link extracted from a social post."""

    platform: Platform
    post_id: str
    post_url: str
    referral_url: str
    author: str
    snippet: str
    source_context: str = ""
    found_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: int | None = None
    link_status: LinkStatus = LinkStatus.UNKNOWN
    status_reason: str = ""
    last_checked_at: datetime | None = None


@dataclass(slots=True)
class PlatformScanResult:
    """Outcome of scanning a single platform during one poll cycle."""

    platform: Platform
    posts_scanned: int = 0
    matches_found: int = 0
    error: str | None = None
    skipped_reason: str | None = None
