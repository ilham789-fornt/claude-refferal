#!/usr/bin/env python3
"""
All-in-One Setup & Launcher untuk Claude Referral Telegram Bot.

Cukup jalankan:
    python3 start.py

Opsi:
    python3 start.py --setup       # Ulangi pengisian Token Telegram, Referensi Link, & Auth X/Threads
    python3 start.py --check-only  # Verifikasi setup tanpa menjalankan bot
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "src"
VENV_DIR = ROOT_DIR / ".venv"
ENV_FILE = ROOT_DIR / ".env"
ENV_EXAMPLE = ROOT_DIR / ".env.example"
REQUIREMENTS_FILE = ROOT_DIR / "requirements.txt"

sys.path.insert(0, str(SRC_DIR))
from claude_referral_bot.config import derive_referral_config  # noqa: E402

PLACEHOLDER_TOKEN = "1234567890:AAF_your_bot_token_here"


def venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def read_env_dict(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, _, v = stripped.partition("=")
        values[k.strip()] = v.strip()
    return values


def write_env_updates(updates: dict[str, str]) -> None:
    base_lines = (
        ENV_FILE.read_text(encoding="utf-8").splitlines()
        if ENV_FILE.exists()
        else ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if ENV_EXAMPLE.exists()
        else []
    )

    seen_keys: set[str] = set()
    new_lines: list[str] = []

    for line in base_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                new_lines.append(f"{key}={updates[key]}")
                seen_keys.add(key)
                continue
        new_lines.append(line)

    for key, val in updates.items():
        if key not in seen_keys:
            new_lines.append(f"{key}={val}")

    ENV_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def ensure_venv_and_deps(install_playwright_browser: bool = True) -> Path:
    # If dependencies are already installed in the active/panel Python environment, reuse it
    current_probe = subprocess.run(
        [sys.executable, "-c", "import aiogram, httpx, playwright, dotenv"],
        capture_output=True,
        text=True,
    )
    if current_probe.returncode == 0:
        return Path(sys.executable)

    py = venv_python()
    if not py.exists():
        print("📦 Membuat virtual environment (.venv)...")
        subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], check=True)

    probe = subprocess.run(
        [str(py), "-c", "import aiogram, httpx, playwright, dotenv"],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        print("⬇️ Menginstal dependensi Python dari requirements.txt...")
        subprocess.run(
            [str(py), "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)],
            check=True,
        )
        skip_pw = os.getenv("SKIP_PLAYWRIGHT_INSTALL", "").lower() in {"1", "true", "yes"}
        if install_playwright_browser and not skip_pw:
            print("🌐 Menginstal browser Chromium untuk Playwright...")
            pw_res = subprocess.run(
                [str(py), "-m", "playwright", "install", "chromium"],
                check=False,
            )
            if pw_res.returncode != 0:
                print(
                    "⚠️ Chromium Playwright gagal diinstal (umum di panel shared/tanpa root); "
                    "bot tetap jalan menggunakan mode HTTP/Web Fallback."
                )

    return py


def needs_wizard(force_setup: bool) -> bool:
    if force_setup:
        return True
    env_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if env_token and env_token != PLACEHOLDER_TOKEN:
        return False
    if not ENV_FILE.exists():
        return True
    env_vals = read_env_dict(ENV_FILE)
    token = env_vals.get("TELEGRAM_BOT_TOKEN", "").strip()
    return not token or token == PLACEHOLDER_TOKEN


def run_setup_wizard(py: Path | None = None) -> None:
    print("\n==============================================")
    print("  🤖 Setup Claude Referral Telegram Bot")
    print("==============================================\n")

    current = read_env_dict(ENV_FILE)
    updates: dict[str, str] = {}

    # 1. Telegram Bot Token
    existing_token = current.get("TELEGRAM_BOT_TOKEN", "").strip()
    if existing_token == PLACEHOLDER_TOKEN:
        existing_token = ""

    while True:
        prompt = "1) Token Bot Telegram dari @BotFather"
        if existing_token:
            masked = existing_token[:8] + "..." + existing_token[-4:]
            raw_token = input(f"{prompt} [Enter pakai: {masked}]: ").strip()
            token = raw_token or existing_token
        else:
            token = input(f"{prompt}: ").strip()
        if token and ":" in token and token != PLACEHOLDER_TOKEN:
            updates["TELEGRAM_BOT_TOKEN"] = token
            break
        print("⚠️ Token tidak valid. Contoh format: 1234567890:AAF... (dapatkan di @BotFather)")

    # 2. Telegram Chat ID
    existing_chat = current.get("TELEGRAM_CHAT_ID", "").strip()
    chat_hint = f" [Enter pakai: {existing_chat}]" if existing_chat else " [Enter untuk lewati, cukup /start di bot]"
    chat_id = input(f"2) Telegram Chat ID tujuan{chat_hint}: ").strip()
    updates["TELEGRAM_CHAT_ID"] = chat_id or existing_chat

    # 3. Referensi Link Referral
    print("\n3) Referensi Link Referral yang dicari")
    print("   Contoh: https://claude.ai/referral/XXXX atau biarkan default.")
    ref_input = input(
        "   Referensi link / keyword [Enter untuk default Claude referral]: "
    ).strip()
    if ref_input:
        queries, regexes = derive_referral_config(ref_input)
        updates["SEARCH_QUERIES"] = ",".join(queries)
        if regexes:
            updates["EXTRA_REFERRAL_REGEX"] = "||".join(regexes)
    elif "SEARCH_QUERIES" not in current:
        queries, regexes = derive_referral_config("")
        updates["SEARCH_QUERIES"] = ",".join(queries)

    # 4. Opsi Auth X & Threads
    print("\n4) Pengaturan Scraping X (Twitter) & Threads:")
    print("   [1] Langsung jalan (Reddit Live 30s + Web Index Fallback untuk X & Threads)")
    print("   [2] Isi cookie X (auth_token + ct0) / Threads (sessionid) dari Cookie-Editor")
    print("   [3] Login X / Threads via jendela browser Chromium sekali")
    choice = input("   Pilih [1/2/3] (default 1): ").strip() or "1"

    if choice == "2":
        x_auth = input("   - X auth_token (Enter jika lewati): ").strip()
        if x_auth:
            updates["X_AUTH_TOKEN"] = x_auth
            x_ct0 = input("   - X ct0 (opsional, Enter jika lewati): ").strip()
            if x_ct0:
                updates["X_CT0"] = x_ct0
        th_sess = input("   - Threads sessionid (Enter jika lewati): ").strip()
        if th_sess:
            updates["THREADS_SESSIONID"] = th_sess
    elif choice == "3" and py is not None:
        if input("   Login ke X sekarang? [y/N]: ").strip().lower() == "y":
            subprocess.run(
                [str(py), str(ROOT_DIR / "scripts" / "save_auth_cookies.py"), "x"],
                cwd=str(ROOT_DIR),
                check=False,
            )
        if input("   Login ke Threads sekarang? [y/N]: ").strip().lower() == "y":
            subprocess.run(
                [str(py), str(ROOT_DIR / "scripts" / "save_auth_cookies.py"), "threads"],
                cwd=str(ROOT_DIR),
                check=False,
            )

    write_env_updates(updates)
    print(f"\n✅ Konfigurasi tersimpan ke {ENV_FILE}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Setup & run Claude Referral Telegram Bot")
    parser.add_argument("--setup", action="store_true", help="Buka ulang wizard konfigurasi")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Hanya cek/siapkan environment tanpa menjalankan bot",
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Jalankan tes diagnostik 1x ke X, Threads, dan Reddit lalu tampilkan detail hasil",
    )
    args = parser.parse_args()

    if args.check_only:
        if needs_wizard(args.setup):
            print("ℹ️ Mode check-only: .env belum terisi lengkap.")
        else:
            print("✅ .env siap.")
        return

    py = ensure_venv_and_deps(install_playwright_browser=True)
    if args.diagnose:
        child_env = os.environ.copy()
        existing_pp = child_env.get("PYTHONPATH", "")
        child_env["PYTHONPATH"] = (
            f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
        )
        subprocess.run(
            [str(py), str(ROOT_DIR / "scripts" / "diagnose.py")],
            cwd=str(ROOT_DIR),
            env=child_env,
            check=False,
        )
        return
    if needs_wizard(args.setup):
        run_setup_wizard(py=py)

    env_vals = read_env_dict(ENV_FILE)
    interval = env_vals.get("POLL_INTERVAL_SECONDS", "6")
    print(f"🚀 Menjalankan Claude Referral Bot (Scan tiap {interval} detik + Auto Cek Link)...")
    print(f"   🔎 Query: {env_vals.get('SEARCH_QUERIES', 'default')}")
    print("   💡 Tekan Ctrl+C untuk berhenti. Jalankan 'python3 start.py --setup' untuk ubah config.\n")

    child_env = os.environ.copy()
    existing_pp = child_env.get("PYTHONPATH", "")
    child_env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)

    try:
        subprocess.run(
            [str(py), "-m", "claude_referral_bot.main"],
            cwd=str(ROOT_DIR),
            env=child_env,
            check=True,
        )
    except KeyboardInterrupt:
        print("\n👋 Bot dihentikan.")


if __name__ == "__main__":
    main()
