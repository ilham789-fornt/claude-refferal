from __future__ import annotations

import html
import logging
from typing import TYPE_CHECKING

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import BotCommand, CallbackQuery, MenuButtonCommands, Message

from .config import Settings
from .formatter import (
    BOT_MENU_COMMANDS,
    build_aiogram_keyboard,
    build_list_aiogram_keyboard,
    build_menu_aiogram_keyboard,
    build_reply_menu_keyboard,
    format_links_list_pages,
    format_match_html,
    format_menu_html,
    format_status_change_html,
)
from .models import LinkStatus, ReferralMatch
from .storage import ReferralStorage

if TYPE_CHECKING:
    from .monitor import ReferralMonitor
    from .scrapers.base import BaseScraper

logger = logging.getLogger(__name__)


def _parse_status_filter(arg: str) -> LinkStatus | None:
    normalized = arg.strip().lower()
    if normalized in {"available", "aktif", "belum", "unused", "valid"}:
        return LinkStatus.AVAILABLE
    if normalized in {"used", "dipakai", "sudah", "expired", "invalid"}:
        return LinkStatus.USED
    if normalized in {"unknown", "manual", "unverified"}:
        return LinkStatus.UNKNOWN
    return None


class TelegramApp:
    """Manages aiogram Bot, command handlers, Garis-3 menu, inline callbacks, and alerts."""

    def __init__(
        self,
        settings: Settings,
        storage: ReferralStorage,
        scrapers: list["BaseScraper"],
    ) -> None:
        if not settings.telegram_bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN wajib diisi di file .env")

        self.settings = settings
        self.storage = storage
        self.scrapers = scrapers
        self.monitor: ReferralMonitor | None = None

        self.bot = Bot(
            token=settings.telegram_bot_token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.dp = Dispatcher()
        self.router = Router()
        self._register_handlers()
        self.dp.include_router(self.router)

    def attach_monitor(self, monitor: "ReferralMonitor") -> None:
        self.monitor = monitor

    def _is_authorized(self, chat_id: int) -> bool:
        allowed = self.settings.telegram_allowed_chat_ids
        return not allowed or chat_id in allowed

    async def _target_chat_ids(self) -> list[int | str]:
        targets: list[int | str] = []
        seen: set[str] = set()
        if self.settings.telegram_chat_id:
            targets.append(self.settings.telegram_chat_id)
            seen.add(str(self.settings.telegram_chat_id))
        for cid in await self.storage.list_subscribers():
            if str(cid) not in seen:
                targets.append(cid)
                seen.add(str(cid))
        return targets

    async def setup_menu_button(self) -> None:
        """Register Telegram's native ≡ (Garis 3) Menu Button and command list."""
        try:
            await self.bot.set_my_commands(
                [BotCommand(command=cmd, description=desc) for cmd, desc in BOT_MENU_COMMANDS]
            )
            await self.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
            logger.info("Telegram Menu Button (≡ Garis 3) berhasil didaftarkan.")
        except Exception as exc:
            logger.warning("Gagal mendaftarkan Telegram Menu Button: %s", exc)

    async def send_match_notification(self, match: ReferralMatch) -> None:
        targets = await self._target_chat_ids()
        if not targets:
            logger.warning(
                "Referral ditemukan (%s) tetapi belum ada chat tujuan. Kirim /start ke bot atau isi TELEGRAM_CHAT_ID.",
                match.referral_url,
            )
            return

        text = format_match_html(match)
        keyboard = build_aiogram_keyboard(match)

        for chat_id in targets:
            try:
                await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
            except Exception:
                logger.exception("Gagal kirim pesan ke chat_id=%s", chat_id)

    async def send_status_change_notification(
        self, match: ReferralMatch, old_status: LinkStatus, new_status: LinkStatus
    ) -> None:
        targets = await self._target_chat_ids()
        if not targets:
            return
        text = format_status_change_html(match, old_status, new_status)
        keyboard = build_aiogram_keyboard(match)
        for chat_id in targets:
            try:
                await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
            except Exception:
                logger.exception("Gagal kirim update status ke chat_id=%s", chat_id)

    async def _render_list_pages(
        self, status_filter: LinkStatus | None = None
    ) -> list[str]:
        stats = await self.storage.get_stats()
        matches = await self.storage.list_matches_by_status(
            status=status_filter, limit=40
        )
        return format_links_list_pages(matches, stats, status_filter=status_filter)

    async def _send_menu(self, message: Message) -> None:
        paused = await self.storage.is_paused()
        stats = await self.storage.get_stats()
        await message.answer(
            format_menu_html(paused, self.settings.poll_interval_seconds, stats),
            reply_markup=build_menu_aiogram_keyboard(paused),
        )

    async def _send_status(self, message: Message) -> None:
        paused = await self.storage.is_paused()
        stats = await self.storage.get_stats()
        last_scan = (
            self.monitor.last_scan_at.strftime("%Y-%m-%d %H:%M:%S UTC")
            if self.monitor and self.monitor.last_scan_at
            else "Belum pernah"
        )
        lines = [
            f"📊 <b>Status Bot:</b> {'⏸️ Dijeda' if paused else '🟢 Berjalan'}",
            f"⏱️ <b>Interval Scan:</b> {self.settings.poll_interval_seconds} detik",
            f"🩺 <b>Auto Cek Link:</b> {'Aktif' if self.settings.auto_check_links else 'Nonaktif'} (re-check tiap {self.settings.recheck_interval_seconds}s)",
            f"🕒 <b>Scan terakhir:</b> {last_scan}",
            f"📦 <b>Total ditemukan:</b> {stats['total']} (X: {stats['x']}, Threads: {stats['threads']}, Reddit: {stats['reddit']}, Bluesky: {stats.get('bluesky', 0)}, HN: {stats.get('hackernews', 0)}, Mastodon: {stats.get('mastodon', 0)}, GitHub: {stats.get('github', 0)}, Web AI: {stats.get('web', 0)})",
            f"🔗 <b>Status Link:</b> 🟢 Aktif: {stats['available']} | 🔴 Dipakai: {stats['used']} | 🟡 Cek Manual: {stats['unknown']}",
            "",
            "<b>Konfigurasi Scraper / Agent:</b>",
        ]
        if self.monitor and getattr(self.monitor, "gemini_agent", None) is not None:
            ai_ready, ai_desc = self.monitor.gemini_agent.extractor_status_summary()
            lines.append(
                f"{'🤖' if ai_ready else '⚪'} <b>Gemini AI Extractor:</b> {html.escape(ai_desc)}"
            )
        for scraper in self.scrapers:
            ready, info = scraper.status_summary()
            icon = "✅" if ready else "⚠️"
            last_res = (
                self.monitor.last_results.get(scraper.platform)
                if self.monitor
                else None
            )
            extra = ""
            if last_res:
                if last_res.error:
                    extra = f" | ❌ Error: {last_res.error[:80]}"
                elif not last_res.skipped_reason:
                    extra = f" | Post dicek: {last_res.posts_scanned}"
            lines.append(f"{icon} <b>{scraper.platform.label}:</b> {info}{extra}")

        await message.answer("\n".join(lines))

    async def _send_list(
        self, message: Message, status_filter: LinkStatus | None = None
    ) -> None:
        pages = await self._render_list_pages(status_filter=status_filter)
        keyboard = build_list_aiogram_keyboard()
        for idx, page_text in enumerate(pages):
            await message.answer(
                page_text,
                reply_markup=keyboard if idx == len(pages) - 1 else None,
                disable_web_page_preview=True,
            )

    async def _send_check(self, message: Message) -> None:
        if not self.monitor:
            await message.answer("⚠️ Monitor belum siap.")
            return
        await message.answer("🩺 Sedang mengecek ulang status link yang belum dipakai / cek manual...")
        changes = await self.monitor.recheck_links(
            limit=25, stale_seconds=0, notify_changes=False
        )
        stats = await self.storage.get_stats()
        lines = [
            "✅ <b>Pengecekan link selesai!</b>",
            f"🔄 Perubahan status terdeteksi: <b>{len(changes)}</b>",
            f"📊 Ringkasan saat ini: 🟢 Belum Dipakai: <b>{stats['available']}</b> | 🔴 Sudah Dipakai: <b>{stats['used']}</b> | 🟡 Cek Manual: <b>{stats['unknown']}</b>",
        ]
        for updated, old_st, new_st in changes[:10]:
            lines.append(
                f"• #{updated.id}: {old_st.badge} → {new_st.badge} (<code>{updated.referral_url}</code>)"
            )
        lines.append("\nKirim /list untuk melihat daftar lengkap.")
        await message.answer("\n".join(lines), disable_web_page_preview=True)

    async def _send_scan(self, message: Message) -> None:
        if not self.monitor:
            await message.answer("⚠️ Monitor belum siap.")
            return
        await message.answer(
            "🔍 Sedang melakukan scan ke semua sumber (X, Threads, Reddit, Bluesky, HN, Mastodon, GitHub, Web AI)..."
        )
        matches, results = await self.monitor.scan_once()
        summary = [
            f"✅ <b>Scan selesai!</b> Ditemukan <b>{len(matches)}</b> link referral baru."
        ]
        for res in results:
            if res.skipped_reason:
                summary.append(f"• {res.platform.label}: dilewati ({res.skipped_reason})")
            elif res.error:
                summary.append(f"• {res.platform.label}: error ({res.error[:80]})")
            else:
                summary.append(
                    f"• {res.platform.label}: {res.posts_scanned} post dicek, {res.matches_found} match baru"
                )
        await message.answer("\n".join(summary))

    async def _send_recent(self, message: Message) -> None:
        matches = await self.storage.recent_matches(limit=5)
        if not matches:
            await message.answer("📭 Belum ada link referral yang tersimpan.")
            return
        for match in matches:
            await message.answer(
                format_match_html(match),
                reply_markup=build_aiogram_keyboard(match),
                disable_web_page_preview=True,
            )

    def _register_handlers(self) -> None:
        @self.router.message(Command("start"))
        async def cmd_start(message: Message) -> None:
            chat_id = message.chat.id
            if not self._is_authorized(chat_id):
                await message.answer("⛔ Chat ini tidak diizinkan mengakses bot.")
                return

            await self.storage.add_subscriber(chat_id)
            lines = [
                "🤖 <b>Claude Referral Scraper Bot Aktif!</b>",
                f"⏱️ Interval scan: setiap <b>{self.settings.poll_interval_seconds} detik</b>",
                f"🩺 Auto cek link aktif: <b>{'Ya' if self.settings.auto_check_links else 'Tidak'}</b>",
                f"🆔 Chat ID terdaftar: <code>{chat_id}</code>",
                "",
                "<b>Status Sumber Media Sosial:</b>",
            ]
            for scraper in self.scrapers:
                ready, info = scraper.status_summary()
                icon = "✅" if ready else "⚠️"
                lines.append(f"{icon} <b>{scraper.platform.label}:</b> {info}")

            lines.extend(
                [
                    "",
                    "<b>Semua Fitur Cepat:</b>",
                    "Tekan tombol <b>≡ Menu (Garis 3)</b> di pojok kiri bawah, atau pilih tombol menu cepat di bawah pesan.",
                    "/menu — Buka menu fitur interaktif",
                    "/list — List link yang belum dipakai vs sudah dipakai",
                    "/check — Cek ulang status semua link aktif/manual",
                    "/status — Cek status scraper & statistik",
                    "/scan — Jalankan pencarian manual sekarang",
                    "/recent — Lihat 5 link referral terakhir",
                    "/used &lt;id&gt; — Tandai link #id sudah dipakai",
                    "/avail &lt;id&gt; — Tandai link #id belum dipakai",
                    "/pause — Jeda pemantauan otomatis",
                    "/resume — Lanjutkan pemantauan otomatis",
                ]
            )
            await message.answer(
                "\n".join(lines),
                reply_markup=build_reply_menu_keyboard(),
            )

        @self.router.message(Command("menu"))
        async def cmd_menu(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            await self._send_menu(message)

        @self.router.message(Command("status"))
        async def cmd_status(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            await self._send_status(message)

        @self.router.message(Command("list"))
        async def cmd_list(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            parts = (message.text or "").split(maxsplit=1)
            status_filter = _parse_status_filter(parts[1]) if len(parts) > 1 else None
            await self._send_list(message, status_filter=status_filter)

        @self.router.message(Command("check"))
        async def cmd_check(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            await self._send_check(message)

        @self.router.message(Command("used"))
        async def cmd_mark_used(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            parts = (message.text or "").split(maxsplit=1)
            if len(parts) < 2 or not parts[1].lstrip("#").isdigit():
                await message.answer("Format: <code>/used 12</code> (isi ID link dari /list)")
                return
            match_id = int(parts[1].lstrip("#"))
            updated = await self.storage.update_link_status(
                match_id, LinkStatus.USED, "Ditandai sudah dipakai oleh pengguna"
            )
            if not updated:
                await message.answer(f"❌ Link #{match_id} tidak ditemukan.")
                return
            await message.answer(
                f"🔴 Link <b>#{match_id}</b> ditandai <b>Sudah Dipakai</b>:\n<code>{updated.referral_url}</code>"
            )

        @self.router.message(Command("avail"))
        async def cmd_mark_avail(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            parts = (message.text or "").split(maxsplit=1)
            if len(parts) < 2 or not parts[1].lstrip("#").isdigit():
                await message.answer("Format: <code>/avail 12</code> (isi ID link dari /list)")
                return
            match_id = int(parts[1].lstrip("#"))
            updated = await self.storage.update_link_status(
                match_id, LinkStatus.AVAILABLE, "Ditandai masih aktif oleh pengguna"
            )
            if not updated:
                await message.answer(f"❌ Link #{match_id} tidak ditemukan.")
                return
            await message.answer(
                f"🟢 Link <b>#{match_id}</b> ditandai <b>Belum Dipakai (Aktif)</b>:\n<code>{updated.referral_url}</code>"
            )

        @self.router.message(Command("scan"))
        async def cmd_scan(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            await self._send_scan(message)

        @self.router.message(Command("pause"))
        async def cmd_pause(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            await self.storage.set_paused(True)
            await message.answer(
                f"⏸️ Pemantauan otomatis ({self.settings.poll_interval_seconds} detik) dijeda. Kirim /resume untuk melanjutkan."
            )

        @self.router.message(Command("resume"))
        async def cmd_resume(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            await self.storage.set_paused(False)
            await message.answer(
                f"▶️ Pemantauan otomatis ({self.settings.poll_interval_seconds} detik) dilanjutkan."
            )

        @self.router.message(Command("recent"))
        async def cmd_recent(message: Message) -> None:
            if not self._is_authorized(message.chat.id):
                return
            await self._send_recent(message)

        # Reply Keyboard shortcut handlers
        @self.router.message(F.text == "☰ Semua Fitur")
        async def btn_menu(message: Message) -> None:
            if self._is_authorized(message.chat.id):
                await self._send_menu(message)

        @self.router.message(F.text == "📋 Daftar Link")
        async def btn_list(message: Message) -> None:
            if self._is_authorized(message.chat.id):
                await self._send_list(message)

        @self.router.message(F.text == "🔍 Scan Sekarang")
        async def btn_scan(message: Message) -> None:
            if self._is_authorized(message.chat.id):
                await self._send_scan(message)

        @self.router.message(F.text == "🩺 Cek Status Link")
        async def btn_check(message: Message) -> None:
            if self._is_authorized(message.chat.id):
                await self._send_check(message)

        @self.router.message(F.text == "📊 Status Bot")
        async def btn_status(message: Message) -> None:
            if self._is_authorized(message.chat.id):
                await self._send_status(message)

        @self.router.message(F.text == "🕒 5 Terakhir")
        async def btn_recent(message: Message) -> None:
            if self._is_authorized(message.chat.id):
                await self._send_recent(message)

        @self.router.callback_query(F.data.startswith("menu_act:"))
        async def cb_menu_action(callback: CallbackQuery) -> None:
            if not callback.message or not self._is_authorized(callback.message.chat.id):
                await callback.answer("Tidak diizinkan", show_alert=True)
                return
            action = (callback.data or "").split(":", 1)[1]
            if action == "list":
                await callback.answer()
                await self._send_list(callback.message, status_filter=None)
            elif action == "list_avail":
                await callback.answer()
                await self._send_list(callback.message, status_filter=LinkStatus.AVAILABLE)
            elif action == "scan":
                await callback.answer("Memulai scan...")
                await self._send_scan(callback.message)
            elif action == "check":
                await callback.answer("Mengecek ulang semua link...")
                await self._send_check(callback.message)
            elif action == "status":
                await callback.answer()
                await self._send_status(callback.message)
            elif action == "recent":
                await callback.answer()
                await self._send_recent(callback.message)
            elif action == "toggle_pause":
                currently_paused = await self.storage.is_paused()
                new_paused = not currently_paused
                await self.storage.set_paused(new_paused)
                stats = await self.storage.get_stats()
                await callback.answer(
                    "⏸️ Bot dijeda" if new_paused else "▶️ Bot dilanjutkan"
                )
                try:
                    await callback.message.edit_text(
                        format_menu_html(
                            new_paused, self.settings.poll_interval_seconds, stats
                        ),
                        reply_markup=build_menu_aiogram_keyboard(new_paused),
                    )
                except Exception:
                    pass

        @self.router.callback_query(F.data.startswith("recheck:"))
        async def cb_recheck(callback: CallbackQuery) -> None:
            if not callback.message or not self._is_authorized(callback.message.chat.id):
                await callback.answer("Tidak diizinkan", show_alert=True)
                return
            raw_id = (callback.data or "").split(":", 1)[1]
            if not raw_id.isdigit():
                await callback.answer("ID tidak valid")
                return
            match = await self.storage.get_match_by_id(int(raw_id))
            if not match:
                await callback.answer("Link tidak ditemukan di database", show_alert=True)
                return
            if not self.monitor:
                await callback.answer("Monitor belum siap")
                return

            await callback.answer("Sedang mengecek status link...")
            updated = await self.monitor.check_single_match(match)
            try:
                await callback.message.edit_text(
                    format_match_html(updated),
                    reply_markup=build_aiogram_keyboard(updated),
                    disable_web_page_preview=True,
                )
            except Exception:
                pass

        @self.router.callback_query(F.data.startswith("mark_used:"))
        async def cb_mark_used(callback: CallbackQuery) -> None:
            if not callback.message or not self._is_authorized(callback.message.chat.id):
                await callback.answer("Tidak diizinkan", show_alert=True)
                return
            raw_id = (callback.data or "").split(":", 1)[1]
            if not raw_id.isdigit():
                return
            updated = await self.storage.update_link_status(
                int(raw_id), LinkStatus.USED, "Ditandai sudah dipakai"
            )
            if not updated:
                await callback.answer("Data tidak ditemukan", show_alert=True)
                return
            await callback.answer("Ditandai 🔴 Sudah Dipakai")
            try:
                await callback.message.edit_text(
                    format_match_html(updated),
                    reply_markup=build_aiogram_keyboard(updated),
                    disable_web_page_preview=True,
                )
            except Exception:
                pass

        @self.router.callback_query(F.data.startswith("mark_avail:"))
        async def cb_mark_avail(callback: CallbackQuery) -> None:
            if not callback.message or not self._is_authorized(callback.message.chat.id):
                await callback.answer("Tidak diizinkan", show_alert=True)
                return
            raw_id = (callback.data or "").split(":", 1)[1]
            if not raw_id.isdigit():
                return
            updated = await self.storage.update_link_status(
                int(raw_id), LinkStatus.AVAILABLE, "Ditandai belum dipakai"
            )
            if not updated:
                await callback.answer("Data tidak ditemukan", show_alert=True)
                return
            await callback.answer("Ditandai 🟢 Belum Dipakai")
            try:
                await callback.message.edit_text(
                    format_match_html(updated),
                    reply_markup=build_aiogram_keyboard(updated),
                    disable_web_page_preview=True,
                )
            except Exception:
                pass

        @self.router.callback_query(F.data.startswith("list:"))
        async def cb_list_filter(callback: CallbackQuery) -> None:
            if not callback.message or not self._is_authorized(callback.message.chat.id):
                await callback.answer("Tidak diizinkan", show_alert=True)
                return
            filter_key = (callback.data or "").split(":", 1)[1]
            status_filter = None if filter_key == "all" else _parse_status_filter(filter_key)
            pages = await self._render_list_pages(status_filter=status_filter)
            await callback.answer()
            keyboard = build_list_aiogram_keyboard()
            try:
                await callback.message.edit_text(
                    pages[0],
                    reply_markup=keyboard if len(pages) == 1 else None,
                    disable_web_page_preview=True,
                )
                for idx, page_text in enumerate(pages[1:], start=1):
                    await callback.message.answer(
                        page_text,
                        reply_markup=keyboard if idx == len(pages) - 1 else None,
                        disable_web_page_preview=True,
                    )
            except Exception:
                pass

        @self.router.callback_query(F.data == "recheck_all")
        async def cb_recheck_all(callback: CallbackQuery) -> None:
            if not callback.message or not self._is_authorized(callback.message.chat.id):
                await callback.answer("Tidak diizinkan", show_alert=True)
                return
            if not self.monitor:
                await callback.answer("Monitor belum siap")
                return
            await callback.answer("Mengecek ulang semua link aktif & manual...")
            await self.monitor.recheck_links(limit=25, stale_seconds=0, notify_changes=False)
            pages = await self._render_list_pages(status_filter=None)
            keyboard = build_list_aiogram_keyboard()
            try:
                await callback.message.edit_text(
                    pages[0],
                    reply_markup=keyboard if len(pages) == 1 else None,
                    disable_web_page_preview=True,
                )
                for idx, page_text in enumerate(pages[1:], start=1):
                    await callback.message.answer(
                        page_text,
                        reply_markup=keyboard if idx == len(pages) - 1 else None,
                        disable_web_page_preview=True,
                    )
            except Exception:
                pass

    async def start_polling(self) -> None:
        await self.setup_menu_button()
        await self.dp.start_polling(self.bot)

    async def close(self) -> None:
        await self.bot.session.close()
