from __future__ import annotations

import asyncio
import logging
import sys

from .config import Settings
from .gemini_agent import GeminiAgent, GeminiWebDiscoveryScraper
from .monitor import ReferralMonitor
from .scrapers import (
    BlueskyScraper,
    GitHubScraper,
    HackerNewsScraper,
    MastodonScraper,
    RedditScraper,
    ThreadsScraper,
    XTwitterScraper,
)
from .storage import ReferralStorage
from .telegram_bot import TelegramApp


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )


async def async_main() -> None:
    configure_logging()
    settings = Settings.from_env()
    storage = ReferralStorage(settings.db_path)
    await storage.init()

    if settings.telegram_chat_id:
        try:
            await storage.add_subscriber(int(settings.telegram_chat_id))
        except ValueError:
            pass

    gemini_agent = GeminiAgent(settings)
    scrapers = [
        RedditScraper(settings),
        XTwitterScraper(settings),
        ThreadsScraper(settings),
        BlueskyScraper(settings),
        HackerNewsScraper(settings),
        MastodonScraper(settings),
        GitHubScraper(settings),
        GeminiWebDiscoveryScraper(gemini_agent),
    ]
    app = TelegramApp(settings=settings, storage=storage, scrapers=scrapers)
    monitor = ReferralMonitor(
        settings=settings,
        storage=storage,
        scrapers=scrapers,
        gemini_agent=gemini_agent,
        on_match=app.send_match_notification,
        on_status_change=app.send_status_change_notification,
    )
    app.attach_monitor(monitor)

    monitor.start()
    try:
        await app.start_polling()
    finally:
        await monitor.stop()
        await app.close()


def run() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()
