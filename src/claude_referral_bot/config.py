from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


def _load_dotenv_if_present(env_path: Path) -> None:
    """Load key=value pairs from .env if it exists."""
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _get_csv(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(slots=True)
class Settings:
    telegram_bot_token: str
    telegram_chat_id: str | None = None
    telegram_allowed_chat_ids: set[int] = field(default_factory=set)

    poll_interval_seconds: int = 6
    max_initial_notifications: int = 5
    max_post_age_hours: int = 1
    max_post_age_minutes: int = 15
    fast_mode: bool = True
    secondary_scan_interval_seconds: int = 45
    link_check_timeout_seconds: int = 4
    dedup_by_referral_url: bool = True
    referral_strict_url_only: bool = False
    extra_referral_regex: list[str] = field(default_factory=list)
    search_queries: list[str] = field(
        default_factory=lambda: [
            "claude.ai/referral",
            "claude.ai/invite",
            "claude.ai",
            "claude referral",
            "claude invite pass",
        ]
    )

    db_path: Path = Path("data/referrals.db")

    reddit_enabled: bool = True
    reddit_user_agent: str = "ClaudeReferralMonitor/1.0 (by /u/claude_finder)"
    reddit_subreddits: list[str] = field(
        default_factory=lambda: [
            "ClaudeAI",
            "Anthropic",
            "ClaudeCode",
            "referralcodes",
            "artificial",
        ]
    )
    reddit_client_id: str | None = None
    reddit_client_secret: str | None = None

    x_enabled: bool = True
    x_bearer_token: str | None = None
    x_username: str | None = None
    x_password: str | None = None
    x_email: str | None = None
    x_auth_token: str | None = None
    x_ct0: str | None = None
    x_storage_state_path: Path = Path("auth_states/x_state.json")
    x_nitter_base_url: str | None = None
    x_scan_home: bool = True
    x_watch_profiles: list[str] = field(default_factory=list)

    threads_enabled: bool = True
    threads_access_token: str | None = None
    threads_username: str | None = None
    threads_password: str | None = None
    threads_sessionid: str | None = None
    threads_csrftoken: str | None = None
    threads_ds_user_id: str | None = None
    threads_storage_state_path: Path = Path("auth_states/threads_state.json")
    threads_scan_home: bool = True
    threads_watch_profiles: list[str] = field(default_factory=list)

    web_search_fallback: bool = True
    playwright_headless: bool = True
    request_timeout_seconds: int = 15
    resolve_short_urls: bool = True

    auto_check_links: bool = True
    notify_used_links: bool = True
    recheck_interval_seconds: int = 300
    recheck_batch_size: int = 5
    notify_status_changes: bool = True
    link_check_use_playwright: bool = False

    bluesky_enabled: bool = True
    bluesky_jetstream_url: str = "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"
    bsky_identifier: str | None = None
    bsky_app_password: str | None = None

    hackernews_enabled: bool = True
    mastodon_enabled: bool = True
    mastodon_instances: list[str] = field(
        default_factory=lambda: ["mastodon.social", "fosstodon.org", "hachyderm.io"]
    )
    github_enabled: bool = True
    github_token: str | None = None

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash-lite"
    gemini_ai_extractor: bool = True
    gemini_max_daily_calls: int = 300
    gemini_web_discovery: bool = True
    gemini_web_search_interval_seconds: int = 300
    gemini_max_daily_searches: int = 40

    @classmethod
    def from_env(cls, env_file: str | Path = ".env") -> "Settings":
        _load_dotenv_if_present(Path(env_file))

        allowed_ids: set[int] = set()
        for raw_id in _get_csv("TELEGRAM_ALLOWED_CHAT_IDS", []):
            try:
                allowed_ids.add(int(raw_id))
            except ValueError:
                continue

        extra_regex_raw = os.getenv("EXTRA_REFERRAL_REGEX", "").strip()
        extra_regex = (
            [p.strip() for p in extra_regex_raw.split("||") if p.strip()]
            if extra_regex_raw
            else []
        )

        chat_id_raw = os.getenv("TELEGRAM_CHAT_ID", "").strip() or None
        if chat_id_raw:
            try:
                allowed_ids.add(int(chat_id_raw))
            except ValueError:
                pass

        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=chat_id_raw,
            telegram_allowed_chat_ids=allowed_ids,
            poll_interval_seconds=_get_int("POLL_INTERVAL_SECONDS", 6, minimum=3),
            max_initial_notifications=_get_int("MAX_INITIAL_NOTIFICATIONS", 5, minimum=0),
            max_post_age_hours=(hours := _get_int("MAX_POST_AGE_HOURS", 1, minimum=0)),
            max_post_age_minutes=_get_int(
                "MAX_POST_AGE_MINUTES",
                hours * 60 if os.getenv("MAX_POST_AGE_HOURS") else 15,
                minimum=0,
            ),
            fast_mode=_get_bool("FAST_MODE", True),
            secondary_scan_interval_seconds=_get_int(
                "SECONDARY_SCAN_INTERVAL_SECONDS", 45, minimum=10
            ),
            link_check_timeout_seconds=_get_int(
                "LINK_CHECK_TIMEOUT_SECONDS", 4, minimum=2
            ),
            dedup_by_referral_url=_get_bool("DEDUP_BY_REFERRAL_URL", True),
            referral_strict_url_only=_get_bool("REFERRAL_STRICT_URL_ONLY", False),
            extra_referral_regex=extra_regex,
            search_queries=_get_csv(
                "SEARCH_QUERIES",
                [
                    "claude.ai/referral",
                    "claude.ai/invite",
                    "claude.ai",
                    "claude referral",
                    "claude invite pass",
                ],
            ),
            db_path=Path(os.getenv("DB_PATH", "data/referrals.db")),
            reddit_enabled=_get_bool("REDDIT_ENABLED", True),
            reddit_user_agent=os.getenv(
                "REDDIT_USER_AGENT",
                "ClaudeReferralMonitor/1.0 (by /u/claude_finder)",
            ).strip(),
            reddit_subreddits=_get_csv(
                "REDDIT_SUBREDDITS",
                ["ClaudeAI", "Anthropic", "ClaudeCode", "referralcodes", "artificial"],
            ),
            reddit_client_id=os.getenv("REDDIT_CLIENT_ID", "").strip() or None,
            reddit_client_secret=os.getenv("REDDIT_CLIENT_SECRET", "").strip() or None,
            x_enabled=_get_bool("X_ENABLED", True),
            x_bearer_token=os.getenv("X_BEARER_TOKEN", "").strip() or None,
            x_username=os.getenv("X_USERNAME", "").strip() or None,
            x_password=os.getenv("X_PASSWORD", "").strip() or None,
            x_email=os.getenv("X_EMAIL", "").strip() or None,
            x_auth_token=os.getenv("X_AUTH_TOKEN", "").strip() or None,
            x_ct0=os.getenv("X_CT0", "").strip() or None,
            x_storage_state_path=Path(
                os.getenv("X_STORAGE_STATE_PATH", "auth_states/x_state.json")
            ),
            x_nitter_base_url=os.getenv("X_NITTER_BASE_URL", "").strip().rstrip("/") or None,
            x_scan_home=_get_bool("X_SCAN_HOME", True),
            x_watch_profiles=[
                p.lstrip("@") for p in _get_csv("X_WATCH_PROFILES", [])
            ],
            threads_enabled=_get_bool("THREADS_ENABLED", True),
            threads_access_token=os.getenv("THREADS_ACCESS_TOKEN", "").strip() or None,
            threads_username=os.getenv("THREADS_USERNAME", "").strip() or None,
            threads_password=os.getenv("THREADS_PASSWORD", "").strip() or None,
            threads_sessionid=os.getenv("THREADS_SESSIONID", "").strip() or None,
            threads_csrftoken=os.getenv("THREADS_CSRFTOKEN", "").strip() or None,
            threads_ds_user_id=os.getenv("THREADS_DS_USER_ID", "").strip() or None,
            threads_storage_state_path=Path(
                os.getenv("THREADS_STORAGE_STATE_PATH", "auth_states/threads_state.json")
            ),
            threads_scan_home=_get_bool("THREADS_SCAN_HOME", True),
            threads_watch_profiles=[
                p.lstrip("@") for p in _get_csv("THREADS_WATCH_PROFILES", [])
            ],
            web_search_fallback=_get_bool("WEB_SEARCH_FALLBACK", True),
            playwright_headless=_get_bool("PLAYWRIGHT_HEADLESS", True),
            request_timeout_seconds=_get_int("REQUEST_TIMEOUT_SECONDS", 15, minimum=3),
            resolve_short_urls=_get_bool("RESOLVE_SHORT_URLS", True),
            auto_check_links=_get_bool("AUTO_CHECK_LINKS", True),
            notify_used_links=_get_bool("NOTIFY_USED_LINKS", True),
            recheck_interval_seconds=_get_int("RECHECK_INTERVAL_SECONDS", 300, minimum=30),
            recheck_batch_size=_get_int("RECHECK_BATCH_SIZE", 5, minimum=1),
            notify_status_changes=_get_bool("NOTIFY_STATUS_CHANGES", True),
            link_check_use_playwright=_get_bool("LINK_CHECK_USE_PLAYWRIGHT", False),
            bluesky_enabled=_get_bool("BLUESKY_ENABLED", True),
            bluesky_jetstream_url=os.getenv(
                "BLUESKY_JETSTREAM_URL",
                "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post",
            ).strip(),
            bsky_identifier=os.getenv("BSKY_IDENTIFIER", "").strip() or None,
            bsky_app_password=os.getenv("BSKY_APP_PASSWORD", "").strip() or None,
            hackernews_enabled=_get_bool("HACKERNEWS_ENABLED", True),
            mastodon_enabled=_get_bool("MASTODON_ENABLED", True),
            mastodon_instances=_get_csv(
                "MASTODON_INSTANCES",
                ["mastodon.social", "fosstodon.org", "hachyderm.io"],
            ),
            github_enabled=_get_bool("GITHUB_ENABLED", True),
            github_token=os.getenv("GITHUB_TOKEN", "").strip() or None,
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip() or None,
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite").strip(),
            gemini_ai_extractor=_get_bool("GEMINI_AI_EXTRACTOR", True),
            gemini_max_daily_calls=_get_int("GEMINI_MAX_DAILY_CALLS", 300, minimum=1),
            gemini_web_discovery=_get_bool("GEMINI_WEB_DISCOVERY", True),
            gemini_web_search_interval_seconds=_get_int(
                "GEMINI_WEB_SEARCH_INTERVAL_SECONDS", 300, minimum=60
            ),
            gemini_max_daily_searches=_get_int("GEMINI_MAX_DAILY_SEARCHES", 40, minimum=1),
        )


def derive_referral_config(reference: str) -> tuple[list[str], list[str]]:
    """Derive SEARCH_QUERIES and EXTRA_REFERRAL_REGEX from a user-provided referral link or query."""
    default_queries = [
        "claude.ai/referral",
        "claude.ai/invite",
        "claude referral",
        "claude invite pass",
    ]
    raw = reference.strip()
    if not raw:
        return default_queries, []

    queries: list[str] = []
    regexes: list[str] = []

    for token in [part.strip() for part in raw.split(",") if part.strip()]:
        looks_like_url = "://" in token or ("." in token and "/" in token)
        if not looks_like_url:
            if token not in queries:
                queries.append(token)
            continue

        normalized = token if "://" in token else f"https://{token}"
        parsed = urlparse(normalized)
        host = parsed.netloc.lower().removeprefix("www.")
        segments = [seg for seg in parsed.path.split("/") if seg]

        if host:
            if len(segments) >= 2:
                # Sample URL like https://claude.ai/referral/ABC123 -> prefix claude.ai/referral
                prefix_path = "/".join(segments[:-1])
                search_term = f"{host}/{prefix_path}"
                pattern = rf"https?://(?:www\.)?{re.escape(host)}/{re.escape(prefix_path)}/[A-Za-z0-9_\-/?=&.%+]+"
            elif len(segments) == 1:
                search_term = f"{host}/{segments[0]}"
                pattern = rf"https?://(?:www\.)?{re.escape(host)}/{re.escape(segments[0])}/[A-Za-z0-9_\-/?=&.%+]+"
            else:
                search_term = host
                pattern = rf"https?://(?:www\.)?{re.escape(host)}/[^\s<>\"'\)\]]+"

            if search_term not in queries:
                queries.append(search_term)
            if pattern not in regexes:
                regexes.append(pattern)

    if not queries:
        queries = default_queries
    return queries, regexes
