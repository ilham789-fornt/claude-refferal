from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, unquote, urlparse, urlunparse

from .models import ReferralMatch, SocialPost

URL_IN_TEXT_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:claude\.ai|anthropic\.com|t\.co|bit\.ly|tinyurl\.com|l\.threads\.(?:net|com)|l\.facebook\.com|l\.instagram\.com|out\.reddit\.com)/[^\s<>\"'\)\]]+",
    re.IGNORECASE,
)

GENERIC_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)

STRONG_REFERRAL_PATTERNS = [
    re.compile(
        r"^https?://(?:www\.)?claude\.ai/(?:referral|referrals|invite|invites|redeem|pass|gift)/[A-Za-z0-9_\-]{4,}(?:[/?=&.%+][A-Za-z0-9_\-/?=&.%+]*)?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^https?://(?:www\.)?anthropic\.com/(?:referral|referrals|invite|invites)/[A-Za-z0-9_\-]{4,}(?:[/?=&.%+][A-Za-z0-9_\-/?=&.%+]*)?$",
        re.IGNORECASE,
    ),
]

REFERRAL_QUERY_KEYS = {"ref", "referral", "referral_code", "invite", "invite_code", "pass", "guest_pass", "code"}

IGNORED_CLAUDE_PATHS = {
    "",
    "/",
    "/new",
    "/login",
    "/signup",
    "/chats",
    "/settings",
    "/pricing",
    "/download",
    "/upgrade",
    "/terms",
    "/privacy",
    "/referral",
    "/referrals",
    "/invite",
    "/invites",
    "/redeem",
    "/pass",
    "/gift",
}

SHORT_LINK_DOMAINS = {
    "t.co",
    "bit.ly",
    "tinyurl.com",
    "ow.ly",
    "buff.ly",
    "is.gd",
    "shorturl.at",
}

REDIRECT_WRAPPER_DOMAINS = {
    "l.threads.net": "u",
    "l.threads.com": "u",
    "l.facebook.com": "u",
    "lm.facebook.com": "u",
    "l.instagram.com": "u",
    "out.reddit.com": "url",
}

REFERRAL_CONTEXT_KEYWORDS = (
    "referral",
    "refferal",
    "referal",
    "reff",
    "invite",
    "guest pass",
    "free pass",
    "pass",
    "redeem",
    "kode",
    "code",
)

TRACKING_QUERY_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "igshid",
    "s",
    "t",
}


def clean_url(raw_url: str) -> str:
    """Normalize scheme and strip trailing punctuation from extracted URLs."""
    url = raw_url.strip().rstrip(".,;:!?\"'»›）】")
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = f"https://{url}"
    return url


def unwrap_redirect_url(url: str) -> str:
    """Unwrap social redirect wrappers such as l.threads.net/?u=... synchronously."""
    cleaned = clean_url(url)
    if not cleaned:
        return ""
    for _ in range(3):
        parsed = urlparse(cleaned)
        host = parsed.netloc.lower()
        param_name = REDIRECT_WRAPPER_DOMAINS.get(host)
        if not param_name:
            break
        qs = parse_qs(parsed.query)
        targets = qs.get(param_name)
        if not targets:
            break
        cleaned = clean_url(unquote(targets[0]))
    return cleaned


def normalize_referral_url(url: str) -> str:
    """Normalize URL for deduplication while preserving referral code/query."""
    unwrapped = unwrap_redirect_url(url)
    if not unwrapped:
        return ""
    parsed = urlparse(unwrapped)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]

    # Drop irrelevant tracking params while keeping referral-bearing params
    if parsed.query:
        kept_parts = []
        for pair in parsed.query.split("&"):
            if not pair:
                continue
            key = pair.split("=", 1)[0].lower()
            if key not in TRACKING_QUERY_PARAMS:
                kept_parts.append(pair)
        query = "&".join(kept_parts)
    else:
        query = ""

    path = parsed.path.rstrip("/") or "/"
    return urlunparse(("https", host, path, "", query, ""))


def is_short_link(url: str) -> bool:
    parsed = urlparse(clean_url(url))
    return parsed.netloc.lower().lstrip("www.") in SHORT_LINK_DOMAINS


def unmask_obfuscated_text(text: str) -> str:
    """Normalize common human link obfuscations like claude[.]ai or hxxps://."""
    s = str(text or "")
    s = re.sub(r"\bhxxps?://", "https://", s, flags=re.IGNORECASE)
    s = re.sub(r"claude\s*(?:\[\.\]|\(dot\)|\s+dot\s+)\s*ai", "claude.ai", s, flags=re.IGNORECASE)
    s = re.sub(r"anthropic\s*(?:\[\.\]|\(dot\)|\s+dot\s+)\s*com", "anthropic.com", s, flags=re.IGNORECASE)
    s = re.sub(
        r"(claude\.ai|anthropic\.com)\s*/\s*(referral|referrals|invite|invites|redeem|pass|gift)\s*/\s*([A-Za-z0-9_\-]{4,})",
        r"\1/\2/\3",
        s,
        flags=re.IGNORECASE,
    )
    return s


def extract_candidate_urls(text: str, extra_urls: Iterable[str] = ()) -> list[str]:
    """Collect and unwrap candidate URLs from text and metadata URLs."""
    seen: set[str] = set()
    results: list[str] = []

    normalized_text = unmask_obfuscated_text(text)
    raw_items = list(extra_urls)
    raw_items.extend(GENERIC_URL_RE.findall(normalized_text))
    raw_items.extend(URL_IN_TEXT_RE.findall(normalized_text))

    for raw in raw_items:
        unwrapped = unwrap_redirect_url(raw)
        if unwrapped and unwrapped not in seen:
            seen.add(unwrapped)
            results.append(unwrapped)
    return results


def is_claude_referral_url(
    url: str,
    post_text: str = "",
    strict_url_only: bool = False,
    extra_patterns: Iterable[re.Pattern[str]] = (),
) -> bool:
    """Check whether a URL is a valid Claude/Anthropic referral or invite link."""
    cleaned = unwrap_redirect_url(url)
    if not cleaned or "…" in cleaned or "..." in cleaned:
        return False

    for pattern in STRONG_REFERRAL_PATTERNS:
        if pattern.match(cleaned):
            return True

    for pattern in extra_patterns:
        if pattern.search(cleaned):
            return True

    parsed = urlparse(cleaned)
    host = parsed.netloc.lower().removeprefix("www.")
    if host not in {"claude.ai", "anthropic.com"}:
        return False

    qs = parse_qs(parsed.query)
    if any(k.lower() in REFERRAL_QUERY_KEYS for k in qs):
        return True

    if strict_url_only:
        return False

    path = parsed.path.rstrip("/")
    if path.lower() in IGNORED_CLAUDE_PATHS:
        return False

    lowered_text = post_text.lower()
    has_claude = "claude" in lowered_text or "anthropic" in lowered_text or host == "claude.ai"
    has_ref_keyword = any(kw in lowered_text for kw in REFERRAL_CONTEXT_KEYWORDS)

    # Require a non-trivial path segment (e.g. /r/xyz or /p/xyz) when relying on context keywords
    return has_claude and has_ref_keyword and len(path) >= 4


REL_AGE_RE = re.compile(
    r"(?:^|\s)(\d+)\s*(s|sec|secs|m|min|mins|h|hr|hrs|d|w|y|detik|menit|jam|hari|minggu)(?:\s|$)",
    re.IGNORECASE,
)
SLASH_DATE_RE = re.compile(r"(?:^|\s)(\d{1,2})/(\d{1,2})/(\d{2,4})(?:\s|$)")
MONTH_DAY_RE = re.compile(
    r"(?:^|\s)(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})(?:,?\s+(\d{4}))?(?:\s|$)",
    re.IGNORECASE,
)
MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def parse_social_timestamp(
    datetime_str: str = "",
    fallback_header: str = "",
    now: datetime | None = None,
) -> datetime | None:
    """Parse ISO/RFC timestamps or short relative social ages ('3m', '1d', '12/12/26')."""
    ref_now = now or datetime.now(timezone.utc)
    raw = (datetime_str or "").strip()

    if raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        try:
            dt = parsedate_to_datetime(raw)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass

    probe = f"{raw} {fallback_header[:60]}".strip()
    if not probe:
        return None

    low = probe.lower()
    if "just now" in low or "baru saja" in low or re.search(r"(?:^|\s)now(?:\s|$)", low):
        return ref_now

    rel_match = REL_AGE_RE.search(probe)
    if rel_match:
        val = int(rel_match.group(1))
        unit = rel_match.group(2).lower()
        if unit in {"s", "sec", "secs", "detik"}:
            return ref_now - timedelta(seconds=val)
        if unit in {"m", "min", "mins", "menit"}:
            return ref_now - timedelta(minutes=val)
        if unit in {"h", "hr", "hrs", "jam"}:
            return ref_now - timedelta(hours=val)
        if unit in {"d", "hari"}:
            return ref_now - timedelta(days=val)
        if unit in {"w", "minggu"}:
            return ref_now - timedelta(weeks=val)
        if unit == "y":
            return ref_now - timedelta(days=365 * val)

    slash_match = SLASH_DATE_RE.search(probe)
    if slash_match:
        a, b, y_raw = int(slash_match.group(1)), int(slash_match.group(2)), int(slash_match.group(3))
        year = 2000 + y_raw if y_raw < 100 else y_raw
        candidates: list[datetime] = []
        for month, day in ((a, b), (b, a)):
            if 1 <= month <= 12 and 1 <= day <= 31:
                try:
                    candidates.append(datetime(year, month, day, tzinfo=timezone.utc))
                except ValueError:
                    continue
        if candidates:
            # Choose whichever valid MM/DD vs DD/MM interpretation is closest to (and not ahead of) ref_now
            past = [c for c in candidates if c <= ref_now + timedelta(days=1)]
            return max(past) if past else candidates[0]

    md_match = MONTH_DAY_RE.search(probe)
    if md_match:
        month = MONTH_MAP[md_match.group(1).lower()]
        day = int(md_match.group(2))
        year = int(md_match.group(3)) if md_match.group(3) else ref_now.year
        try:
            dt = datetime(year, month, day, tzinfo=timezone.utc)
            if not md_match.group(3) and dt > ref_now + timedelta(days=2):
                dt = datetime(year - 1, month, day, tzinfo=timezone.utc)
            return dt
        except ValueError:
            pass

    return None


def is_post_fresh(
    post: SocialPost,
    max_age_hours: int = 0,
    max_age_minutes: int | None = None,
    now: datetime | None = None,
) -> bool:
    """Return True if post has no known timestamp or was created within the allowed freshness window."""
    limit_minutes = (
        max_age_minutes
        if max_age_minutes is not None
        else max(0, max_age_hours) * 60
    )
    if limit_minutes <= 0:
        return True

    ref_now = now or datetime.now(timezone.utc)
    created = post.created_at
    if created is None:
        # Check short header line (first line before body) for relative age like '1d' or '12/12/26'
        header_part = (post.text.splitlines()[0] if post.text else "")[:60]
        created = parse_social_timestamp("", header_part, now=ref_now)
    if created is None:
        return True

    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (ref_now - created) <= timedelta(minutes=limit_minutes)


def compile_extra_patterns(raw_patterns: Iterable[str]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for raw in raw_patterns:
        try:
            compiled.append(re.compile(raw, re.IGNORECASE))
        except re.error:
            continue
    return compiled


def make_snippet(text: str, max_len: int = 220) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def extract_matches_from_post(
    post: SocialPost,
    strict_url_only: bool = False,
    extra_patterns: Iterable[re.Pattern[str]] = (),
) -> list[ReferralMatch]:
    """Extract all unique Claude referral matches from a SocialPost."""
    candidates = extract_candidate_urls(post.text, post.candidate_urls)
    seen_norm: set[str] = set()
    matches: list[ReferralMatch] = []

    for url in candidates:
        if not is_claude_referral_url(
            url,
            post_text=post.text,
            strict_url_only=strict_url_only,
            extra_patterns=extra_patterns,
        ):
            continue
        norm = normalize_referral_url(url)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        matches.append(
            ReferralMatch(
                platform=post.platform,
                post_id=post.post_id,
                post_url=post.post_url,
                referral_url=norm,
                author=post.author or "unknown",
                snippet=make_snippet(post.text),
                source_context=post.source_context,
            )
        )
    return matches
