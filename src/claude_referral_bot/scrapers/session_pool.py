from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)


def parse_proxy_config(proxy: str | None) -> dict[str, str] | None:
    """Parse a proxy URL into Playwright's proxy config without leaking credentials."""
    raw = str(proxy or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"http://{raw}"
    try:
        parsed = urlparse(raw)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host:
        return None
    scheme = parsed.scheme or "http"
    server = f"{scheme}://{host}"
    if port:
        server = f"{server}:{port}"
    config: dict[str, str] = {"server": server}
    if parsed.username:
        config["username"] = unquote(parsed.username)
    if parsed.password:
        config["password"] = unquote(parsed.password)
    return config


def mask_proxy(proxy: str | None) -> str:
    """Return a log-safe proxy description, stripping username/password."""
    config = parse_proxy_config(proxy)
    if not config:
        return "direct"
    return config["server"]


@dataclass(slots=True)
class SessionSlot:
    index: int
    label: str
    data: dict[str, Any]
    proxy: str | None = None
    proxy_config: dict[str, str] | None = None
    failures: int = 0
    empty_streak: int = 0
    cooldown_until: float = 0.0
    last_error: str = ""
    cooldown_seconds: float = 300.0
    max_cooldown_seconds: float = 1800.0


class SessionPool:
    """Round-robin account/session pool with cooldown + proxy pinning."""

    def __init__(
        self,
        sessions: list[dict[str, Any]],
        proxies: list[str] | None = None,
        cooldown_seconds: int = 300,
    ) -> None:
        proxy_list = [str(p).strip() for p in (proxies or []) if str(p).strip()]
        self.slots: list[SessionSlot] = []
        for idx, raw in enumerate(sessions):
            if not isinstance(raw, dict):
                continue
            proxy = str(raw.get("proxy") or "").strip() or (
                proxy_list[idx % len(proxy_list)] if proxy_list else None
            )
            label = str(raw.get("label") or f"session-{idx + 1}")
            self.slots.append(
                SessionSlot(
                    index=len(self.slots),
                    label=label,
                    data=dict(raw),
                    proxy=proxy,
                    proxy_config=parse_proxy_config(proxy),
                    cooldown_seconds=float(max(1, cooldown_seconds)),
                )
            )
        self._cursor = 0

    def __len__(self) -> int:
        return len(self.slots)

    def acquire(self) -> SessionSlot | None:
        """Pick next available slot in round-robin order. None if all are cooling."""
        if not self.slots:
            return None
        now = time.monotonic()
        total = len(self.slots)
        for offset in range(total):
            idx = (self._cursor + offset) % total
            slot = self.slots[idx]
            if slot.cooldown_until <= now:
                self._cursor = (idx + 1) % total
                return slot
        return None

    def mark_success(self, slot: SessionSlot) -> None:
        slot.failures = 0
        slot.empty_streak = 0
        slot.last_error = ""
        slot.cooldown_until = 0.0

    def mark_failure(
        self,
        slot: SessionSlot,
        reason: str = "",
        cooldown_seconds: float | None = None,
    ) -> None:
        slot.failures += 1
        slot.empty_streak = 0
        slot.last_error = str(reason or "")[:240]
        if cooldown_seconds is None:
            duration = slot.cooldown_seconds * (2 ** min(slot.failures - 1, 3))
        else:
            duration = float(cooldown_seconds)
        duration = min(max(1.0, duration), slot.max_cooldown_seconds)
        slot.cooldown_until = time.monotonic() + duration
        logger.warning(
            "Session %s (proxy=%s) masuk cooldown %.0fs: %s",
            slot.label,
            mask_proxy(slot.proxy),
            duration,
            slot.last_error or "unknown",
        )

    def record_empty(
        self,
        slot: SessionSlot,
        reason: str = "0 hasil",
        threshold: int = 2,
    ) -> bool:
        """Count empty result streaks; put slot into cooldown only after threshold."""
        slot.empty_streak += 1
        if slot.empty_streak >= threshold:
            self.mark_failure(slot, reason=reason)
            return True
        return False

    def all_cooling(self) -> bool:
        if not self.slots:
            return True
        now = time.monotonic()
        return all(slot.cooldown_until > now for slot in self.slots)

    def status_summary(self) -> str:
        now = time.monotonic()
        parts = []
        for slot in self.slots:
            state = "cooling" if slot.cooldown_until > now else "ready"
            parts.append(f"{slot.label}@{mask_proxy(slot.proxy)}:{state}")
        return ", ".join(parts)
