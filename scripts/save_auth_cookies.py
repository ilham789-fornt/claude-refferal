#!/usr/bin/env python3
"""
Helper untuk login sekali ke X atau Threads lewat browser Chromium/Chrome
dan menyimpan session/cookies ke auth_states/*.json.

Jalankan:
    python scripts/save_auth_cookies.py x
    python scripts/save_auth_cookies.py threads
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

TARGETS = {
    "x": ("https://x.com/i/flow/login", Path("auth_states/x_state.json")),
    "threads": ("https://www.threads.com/login", Path("auth_states/threads_state.json")),
}


async def save_state(platform: str) -> None:
    if platform not in TARGETS:
        print(f"Platform tidak dikenal: {platform}. Pilih: x atau threads")
        sys.exit(1)

    login_url, output_path = TARGETS[platform]
    output_path.parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as pw:
        launch_kwargs = {
            "headless": False,
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        try:
            browser = await pw.chromium.launch(channel="chrome", **launch_kwargs)
        except Exception:
            browser = await pw.chromium.launch(**launch_kwargs)

        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = await context.new_page()
        await page.goto(login_url, wait_until="domcontentloaded")

        print(f"\n[1] Silakan login ke {platform.upper()} di jendela browser yang terbuka.")
        print("[2] Setelah berhasil login dan masuk ke beranda, kembali ke terminal ini lalu tekan ENTER...")
        input()

        await context.storage_state(path=str(output_path))
        print(f"✅ Session berhasil disimpan ke: {output_path}")
        await browser.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Pemakaian: python scripts/save_auth_cookies.py [x|threads]")
        sys.exit(1)
    asyncio.run(save_state(sys.argv[1].lower()))
